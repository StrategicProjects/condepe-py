"""HTTP layer: the canonical Observatory endpoint, with the Hugging Face
mirror as fallback, and a disk cache keyed by catalogue version.

Both backends serve the *same relative paths* (``catalogo.json``,
``<source>/<source>.parquet``, ``MANIFESTO.sha256``), so a file is always
addressed by its path in the catalogue. The mirror exists for availability:
the canonical server is a single machine in Pernambuco, and its network may
one day restrict access from outside Brazil.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests
from platformdirs import user_cache_dir

from . import _msg

CANONICAL_URL = "https://cf.pe.gov.br/observatorio/dados/atual"
MIRROR_URL = "https://huggingface.co/datasets/mlkwy/observatorio-pernambuco/resolve/main"
USER_AGENT = "condepe Python package (https://github.com/StrategicProjects/condepe-py)"

_TIMEOUT = 60.0
_CATALOG_MAX_AGE = 6 * 3600  # seconds a cached catalogue is trusted without asking
_TRANSIENT = {429, 500, 502, 503, 504}


class CondepeError(RuntimeError):
    """Classe base dos erros do condepe."""


class HttpError(CondepeError):
    """Nem o endereço canônico nem o espelho responderam."""


class IntegrityError(CondepeError):
    """Um arquivo baixado não confere com o SHA-256 do catálogo, ou o catálogo
    traz um caminho que sairia da pasta de cache."""


class CondepeWarning(UserWarning):
    """Avisos do condepe: filtro sem observações, citação sem versão, pasta de
    cache sem o registro do pacote."""


def set_timeout(seconds: float = 60.0) -> None:
    """Define o tempo limite, em segundos, de cada requisição HTTP."""
    global _TIMEOUT
    if not isinstance(seconds, (int, float)) or isinstance(seconds, bool) or seconds <= 0:
        raise ValueError("`seconds` must be a positive number.")
    _TIMEOUT = float(seconds)


def base_urls() -> list[str]:
    """Backends in the order they are tried: canonical, then mirror.

    ``CONDEPE_URL`` and ``CONDEPE_MIRROR_URL`` override them (an empty
    ``CONDEPE_MIRROR_URL`` disables the fallback).
    """
    canonical = os.environ.get("CONDEPE_URL", CANONICAL_URL).rstrip("/")
    mirror = os.environ.get("CONDEPE_MIRROR_URL", MIRROR_URL).rstrip("/")
    return [u for u in (canonical, mirror) if u]


def cache_dir() -> Path:
    """Pasta do cache em disco (``CONDEPE_CACHE_DIR`` a substitui)."""
    return Path(os.environ.get("CONDEPE_CACHE_DIR") or user_cache_dir("condepe"))


# O pacote só apaga o que ele mesmo criou. `.condepe-cache` lista, um por
# linha, os itens de primeiro nível que ele gravou na pasta (`catalogo.json`,
# a pasta de cada versão, `malha`): a pasta pode ter outros conteúdos.
_MARKER = ".condepe-cache"
_COMPONENT = re.compile(r"^(?!\.{1,2}$)[^/\\*?\[\x00-\x1f]+$")


def _is_component(name: object) -> bool:
    """Serve de componente de caminho? (sem separador, ``.``/``..``, vazio)"""
    return (
        isinstance(name, str)
        and bool(_COMPONENT.match(name))
        and not name.startswith("~")
        and not re.match(r"^[A-Za-z]:", name)
    )


def safe_rel(path: object, what: str = "path", single: bool = False) -> str:
    """Recusa caminho que sairia da pasta de cache.

    ``versao``, ``caminho``, ``edicao`` e ``arquivo`` vêm do catálogo e do
    manifesto (JSON baixado da rede) e viram caminhos em disco e endereços.
    Cada componente é conferido antes de qualquer requisição ou escrita.
    """
    partes = path.split("/") if isinstance(path, str) else []
    ok = bool(partes) and all(_is_component(p) for p in partes) and (not single or len(partes) == 1)
    if not ok:
        raise IntegrityError(
            f"Unsafe {what} in the published metadata: {path!r}. Nothing was written; "
            "the catalogue or manifest may be corrupted."
        )
    return path  # type: ignore[return-value]


def _registry(root: Path | None = None) -> list[str] | None:
    """Os itens registrados; ``None`` se a pasta não tem o registro."""
    arq = (root or cache_dir()) / _MARKER
    try:
        linhas = arq.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    return list(dict.fromkeys(ln for ln in linhas if ln and not ln.startswith("#")))


def _write_registry(root: Path, itens: list[str]) -> None:
    cab = (
        "# Cache do pacote condepe (Python). Itens criados pelo pacote nesta pasta, um por linha;\n"
        "# só eles são apagados por condepe_cache_clear() e pela limpeza de versões antigas.\n"
    )
    corpo = "".join(f"{i}\n" for i in dict.fromkeys(itens))
    write_atomic((cab + corpo).encode("utf-8"), root / _MARKER)


def _adopt(root: Path) -> list[str] | None:
    """Cache de uma versão anterior do pacote, sem registro.

    Na pasta padrão, que é só do pacote, tudo o que está lá é adotado. Numa
    pasta escolhida pelo usuário nada é adotado às cegas: os itens entram no
    registro à medida que o pacote os usa.
    """
    if root.resolve() != Path(user_cache_dir("condepe")).resolve() or not root.exists():
        return None
    # Só o que as versões anteriores gravavam: o catálogo, a malha e as pastas
    # com nome de versão do catálogo.
    itens = [
        p.name
        for p in root.iterdir()
        if p.name in ("catalogo.json", "malha") or _is_version(p.name)
    ]
    _write_registry(root, itens)
    return itens


def _is_version(name: str) -> bool:
    """Nome de versão do catálogo (``AAAA-MM-DD_HHMMSS``): ordena no tempo."""
    return bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}_\d{6}", name))


def register(name: str, folder: bool = True) -> None:
    """Cria (se preciso) um item de primeiro nível e o registra como do pacote.

    Uma pasta que já existia sem estar no registro não é do pacote, mesmo com
    o nome de uma versão ou ``malha``: ele pode ler e gravar arquivos lá, mas
    não a registra, e por isso nunca a apaga. ``folder=False`` é para um
    arquivo que o pacote sempre regrava por inteiro (``catalogo.json``).
    """
    root = cache_dir()
    root.mkdir(parents=True, exist_ok=True)
    atuais = _registry(root)
    if atuais is None:
        atuais = _adopt(root) or []
    if name in atuais:
        return
    if folder:
        alvo = root / name
        if alvo.exists() or alvo.is_symlink():
            return  # já estava lá, de outra origem: não é nosso
        alvo.mkdir(parents=True)
    _write_registry(root, [*(_registry(root) or []), name])


def check_contained(dest: Path) -> None:
    """O destino resolvido fica dentro da pasta de cache?

    A conferência textual dos componentes não vê um link simbólico posto
    dentro do cache: aqui a pasta do destino é resolvida no sistema de
    arquivos e comparada com a raiz.
    """
    raiz = cache_dir().resolve()
    pasta = dest.parent.resolve()
    if pasta != raiz and raiz not in pasta.parents:
        raise IntegrityError(
            f"{dest} resolve para fora da pasta de cache: há um link dentro do cache "
            "apontando para outro lugar. Nada foi gravado."
        )


def write_atomic(raw: bytes, dest: Path) -> None:
    """Grava num temporário de nome único na mesma pasta e troca pelo destino."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    check_contained(dest)
    fd, tmp = tempfile.mkstemp(prefix=".condepe-tmp-", dir=dest.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
        os.replace(tmp, dest)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def read_json(path: Path, valido: Any) -> dict[str, Any] | None:
    """Um JSON do cache; ausente, truncado ou de estrutura inválida vale ``None``."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if valido(data) else None


def valid_catalog(x: Any) -> bool:
    """O catálogo tem a estrutura que o pacote lê?

    A mesma conferência vale para o que chega da rede e para o que está no
    cache: ``versao`` é um texto, e cada fonte e cada referência é um objeto
    com identificador.
    """

    def com_id(itens: Any, campo: str) -> bool:
        return isinstance(itens, list) and all(
            isinstance(i, dict) and isinstance(i.get(campo), str) for i in itens
        )

    return (
        isinstance(x, dict)
        and isinstance(x.get("versao"), str)
        and bool(x["versao"])
        and com_id(x.get("fontes"), "id_fonte")
        and (x.get("referencias") is None or com_id(x["referencias"], "id"))
    )


def is_fresh(path: Path) -> bool:
    """O arquivo existe e tem menos que o prazo do catálogo (6 horas)?"""
    try:
        return time.time() - path.stat().st_mtime < _CATALOG_MAX_AGE
    except OSError:
        return False


def clear_cache() -> Path:
    """Apaga o cache do pacote e devolve a pasta.

    Só o que o pacote criou é apagado (o registro fica em ``.condepe-cache``);
    outros arquivos e subpastas que estejam na mesma pasta não são tocados.
    Numa pasta sem o registro, avisa e não apaga nada.
    """
    import warnings

    d = cache_dir()
    if not d.exists():
        _msg.inform(f"No condepe cache found at {d}.")
        return d
    registro = _registry(d)
    if registro is None:
        registro = _adopt(d)
    if registro is None:
        warnings.warn(
            f"{d} não tem o registro do cache do condepe ({_MARKER}); nada foi apagado: "
            "o pacote só remove o que ele mesmo criou.",
            CondepeWarning,
            stacklevel=2,
        )
        return d
    sobrou = _remove_items(d, registro)
    if sobrou:
        # O que não saiu continua registrado: uma nova tentativa ainda o alcança.
        _write_registry(d, sobrou)
        warnings.warn(
            f"Não foi possível apagar do cache: {', '.join(sobrou)} (arquivo em uso ou sem "
            "permissão de escrita).",
            CondepeWarning,
            stacklevel=2,
        )
        return d
    (d / _MARKER).unlink(missing_ok=True)
    if not any(d.iterdir()):  # a pasta só sai se ficou vazia: o resto não é do pacote
        d.rmdir()
    _msg.success(f"Cleared condepe cache at {d}.")
    return d


def _remove_items(root: Path, itens: list[str]) -> list[str]:
    """Apaga itens registrados e devolve os que continuam no disco."""
    itens = [n for n in itens if _is_component(n)]
    for nome in itens:
        p = root / nome
        try:
            if p.is_dir() and not p.is_symlink():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.unlink(missing_ok=True)
        except OSError:
            pass
    return [n for n in itens if (root / n).exists() or (root / n).is_symlink()]


def _get(url: str) -> bytes:
    """One GET with up to three tries on transient failures."""
    last: Exception | None = None
    for attempt in range(3):
        try:
            resp = requests.get(url, timeout=_TIMEOUT, headers={"User-Agent": USER_AGENT})
        except requests.RequestException as exc:  # connection, DNS, timeout
            last = exc
        else:
            if resp.status_code == 200:
                return resp.content
            last = HttpError(f"HTTP {resp.status_code} from {url}")
            if resp.status_code not in _TRANSIENT:
                break
        if attempt < 2:
            time.sleep(2**attempt)
    raise HttpError(str(last))


def versioned_base(base: str, version: str) -> str:
    """The backend address of one published *version* (immutable), not of ``atual``.

    The canonical server keeps the last versions beside ``atual/``; the
    Hugging Face mirror tags each version, so ``resolve/main`` becomes
    ``resolve/<version>``. Any other base is assumed to keep ``<version>/``
    next to the current tree.
    """
    if base.endswith("/resolve/main"):
        return f"{base[: -len('main')]}{version}"
    if base.endswith("/atual"):
        return f"{base[: -len('atual')]}{version}"
    return f"{base}/{version}"


def fetch(path: str, version: str | None = None) -> bytes:
    """Fetch a relative path from the first backend that answers.

    With ``version``, the path is read from that version's immutable tree
    instead of the current one.
    """
    errors = []
    for base in base_urls():
        root = versioned_base(base, version) if version else base
        url = f"{root}/{quote(path)}"
        try:
            return _get(url)
        except HttpError as exc:
            errors.append(f"{base}: {exc}")
            if base != base_urls()[-1]:
                _msg.step("Canonical endpoint unavailable; trying the mirror.")
    raise HttpError("Could not reach the Observatory data. " + "; ".join(errors))


def catalog_json(refresh: bool = False) -> dict[str, Any]:
    """The published catalogue, from the disk cache when recent enough."""
    path = cache_dir() / "catalogo.json"
    campos = valid_catalog
    if not refresh and is_fresh(path):
        # Um catálogo truncado no cache vale como ausente: é baixado de novo.
        cached = read_json(path, campos)
        if cached is not None:
            # Um catálogo válido nesse nome é do pacote, também o de versões
            # anteriores, que não tinham registro.
            register("catalogo.json", folder=False)
            return cached
    try:
        raw = fetch("catalogo.json")
    except HttpError:
        # A stale catalogue is better than none: the files it lists are
        # immutable per version and stay valid in the cache.
        cached = read_json(path, campos)
        if cached is not None:
            _msg.step("Using the cached catalogue; the Observatory could not be reached.")
            return cached
        raise
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    if not valid_catalog(data):
        # Nada é gravado: a cópia válida que houver no cache continua lá.
        raise CondepeError("Unexpected catalogue format (no `versao`/`fontes`).")
    register("catalogo.json", folder=False)
    write_atomic(raw, path)
    return data


def cached_file(path: str, sha256: str, version: str, refresh: bool = False) -> Path:
    """Path to a verified local copy of a catalogue file, downloading if needed."""
    safe_rel(version, "version", single=True)
    safe_rel(path, "file path")
    dest = cache_dir() / version / path
    if not refresh and dest.exists() and _sha256(dest.read_bytes()) == sha256:
        return dest
    try:
        raw = fetch(path)
    except HttpError:
        # O arquivo pode ter saído de `atual/` numa publicação posterior: a
        # árvore da própria versão é imutável e é tentada antes de desistir.
        raw = fetch(path, version=version)
    got = _sha256(raw)
    if got != sha256:
        # The current tree moved on since this catalogue was cached (a new
        # version was published): the version's own tree is immutable.
        try:
            raw = fetch(path, version=version)
            got = _sha256(raw)
        except HttpError:
            pass
    if got != sha256:
        raise IntegrityError(
            f"{path}: sha256 {got[:12]}… differs from the catalogue ({sha256[:12]}…). "
            "The publication may be in progress; try again in a few minutes, "
            "or pass refresh=True to re-read the catalogue."
        )
    register(version)
    write_atomic(raw, dest)
    _prune_old_versions(version)
    return dest


def _prune_old_versions(keep: str) -> None:
    """Drop cached files of other catalogue versions (they are superseded).

    ``malha/`` holds the municipal meshes, versioned on their own.
    """
    root = cache_dir()
    registro = _registry(root) or []
    # Só o que o pacote registrou e só versões ANTERIORES à corrente (o nome
    # ordena no tempo): uma sessão ainda no catálogo antigo não apaga a versão
    # nova que outra acabou de baixar.
    velhas = [n for n in registro if _is_version(n) and _is_version(keep) and n < keep]
    if not velhas:
        return
    sobrou = _remove_items(root, velhas)
    saiu = [n for n in velhas if n not in sobrou]
    _write_registry(root, [n for n in (_registry(root) or []) if n not in saiu])


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()
