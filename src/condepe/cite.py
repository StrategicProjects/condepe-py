"""Como citar: a fonte original primeiro, o Observatório como organizador."""

from __future__ import annotations

import warnings
from collections.abc import Iterable

import pandas as pd

from . import _client
from .data import CITATION, SOURCE_CITATION, version_text


def condepe_cite(
    x: pd.DataFrame | str | Iterable[str] | None = None,
    version: str | Iterable[str] | None = None,
) -> pd.Series | str:
    """Citação dos dados: a fonte original primeiro, o Observatório como organizador.

    Os números do Observatório são das fontes originais (IBGE, Ministério da
    Saúde, INEP, ...); a Condepe/Fidem os coleta, padroniza e organiza.

    Parameters
    ----------
    x:
        Um resultado de :func:`condepe_data` ou :func:`condepe_series` — também
        depois de filtrar ou concatenar: a citação sai das colunas
        ``id_fonte`` e ``fonte_original``, uma por fonte presente; ou um ou
        mais identificadores de fonte, procurados no catálogo; ou nada, para a
        citação do acervo inteiro.
    version:
        Versão (ou versões) do catálogo a citar quando ``x`` é um DataFrame.
        ``None`` usa ``x.attrs["version"]``. A função não supõe que dados sem
        esse atributo sejam da versão corrente do catálogo: se ele se perdeu
        (ao gravar em CSV e ler de novo, por exemplo), a citação sai com
        "versão não registrada", com um aviso. Ao juntar dados baixados em
        versões diferentes, passe todas aqui.

    Returns
    -------
    pandas.Series | str
        Uma citação por fonte, indexada pelo ``id_fonte``; ou, sem ``x``, a
        citação do acervo.

    Examples
    --------
    >>> condepe_data("sidra_populacao_estimada").pipe(condepe_cite)  # doctest: +SKIP
    >>> condepe_cite("datasus_sinasc")                              # doctest: +SKIP
    >>> condepe_cite()                                              # doctest: +SKIP
    """
    if x is None:
        return CITATION.format(version=_client.catalog_json()["versao"])
    if version is not None:
        vs = [version] if isinstance(version, str) else list(version)
        if not vs or any(not isinstance(v, str) or not v for v in vs):
            raise ValueError("`version` must be one or more non-empty strings.")
    if isinstance(x, pd.DataFrame):
        if not {"id_fonte", "fonte_original"} <= set(x.columns):
            raise ValueError("`x` must have the columns `id_fonte` and `fonte_original`.")
        pares = x[["id_fonte", "fonte_original"]].drop_duplicates()
        if pares.isna().any().any() or (pares.astype(str) == "").any().any():
            raise ValueError(
                "`x` has rows without `id_fonte` or `fonte_original`: there is nothing to "
                "cite for them. Check the join that produced these missing values."
            )
        versao = version_text(version if version is not None else x.attrs.get("version"))
        if len(pares) and version is None and not x.attrs.get("version"):
            # Nunca a versão corrente do catálogo: os dados podem ser de outra.
            warnings.warn(
                '`x` does not carry the catalogue version (x.attrs["version"]); the citation '
                "goes without it. Pass it in `version`.",
                _client.CondepeWarning,
                stacklevel=2,
            )
        entradas = pares.to_dict("records")
    else:
        ids = [x] if isinstance(x, str) else list(dict.fromkeys(x))
        if not ids:
            entradas, versao = [], ""  # nada a citar: sem consultar o catálogo
            cat = None
        else:
            cat = _client.catalog_json()
        if cat is not None:
            por_id = {f["id_fonte"]: f for f in cat["fontes"]}
            desconhecidas = [i for i in ids if i not in por_id]
            if desconhecidas:
                raise ValueError(f"Unknown source(s): {', '.join(map(str, desconhecidas))}.")
            entradas = [por_id[i] for i in ids]
            versao = version_text(cat["versao"])
    return pd.Series(
        [
            SOURCE_CITATION.format(
                fonte_original=e["fonte_original"], id_fonte=e["id_fonte"], version=versao
            )
            for e in entradas
        ],
        index=pd.Index([e["id_fonte"] for e in entradas], name="id_fonte"),
        name="citacao",
        dtype=object,
    )
