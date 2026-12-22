"""Funções públicas: catálogo, indicadores, fontes inteiras, séries, localidades.

Toda fonte do Observatório é publicada no mesmo formato longo (uma observação
por linha, 15 colunas). Os nomes das colunas ficam em português, como
publicados, para que os resultados possam ser rastreados até os arquivos
oficiais.
"""

from __future__ import annotations

import math
import re
import warnings
from collections.abc import Iterable
from typing import Any

import pandas as pd
import pyarrow.parquet as pq

from . import _client, _msg

# Os números são das fontes originais; a Condepe/Fidem os coleta, padroniza
# e organiza. A citação põe a fonte original primeiro.
CITATION = (
    "Fontes originais indicadas em cada série (coluna fonte_original); dados "
    "coletados, padronizados e organizados pela Condepe/Fidem no Observatório "
    "de Pernambuco, versão {version}, https://cf.pe.gov.br/observatorio."
)
SOURCE_CITATION = (
    "{fonte_original}. Dados organizados pela Condepe/Fidem no Observatório de "
    "Pernambuco (fonte {id_fonte}), {version}, "
    "https://cf.pe.gov.br/observatorio/fontes/{id_fonte}."
)


def version_text(version: str | Iterable[str] | None) -> str:
    """``"versão X"``, ``"versões X e Y"`` ou ``"versão não registrada"``."""
    vs = [] if version is None else [version] if isinstance(version, str) else list(version)
    vs = list(dict.fromkeys(str(v) for v in vs))
    if not vs:
        return "versão não registrada"
    if len(vs) == 1:
        return f"versão {vs[0]}"
    return f"versões {', '.join(vs[:-1])} e {vs[-1]}"


_CATALOG_COLUMNS = [
    "id_fonte",
    "eixo",
    "tema",
    "assunto",
    "descricao",
    "fonte_original",
    "linhas",
    "indicadores",
    "localidades",
    "ano_inicio",
    "ano_fim",
]


def condepe_catalog(refresh: bool = False) -> pd.DataFrame:
    """Fontes publicadas pelo Observatório.

    Parameters
    ----------
    refresh:
        Ignora o catálogo em cache (válido por 6 horas) e consulta o servidor.

    Returns
    -------
    pandas.DataFrame
        Uma linha por fonte (``id_fonte``), com eixo, tema, descrição, órgão
        de origem, número de linhas, de indicadores e de localidades, e os
        anos cobertos. ``attrs["version"]`` traz a versão do catálogo e
        ``attrs["citation"]``, a citação.
    """
    cat = _client.catalog_json(refresh=refresh)
    df = pd.DataFrame([{k: f.get(k) for k in _CATALOG_COLUMNS} for f in cat["fontes"]])
    df.attrs["version"] = cat["versao"]
    df.attrs["citation"] = CITATION.format(version=cat["versao"])
    return df


def _source_entry(source: str, cat: dict[str, Any]) -> dict[str, Any]:
    for f in cat["fontes"]:
        if f["id_fonte"] == source:
            return f
    raise ValueError(
        f"Unknown source {source!r}. See condepe_catalog() for the {len(cat['fontes'])} available."
    )


def condepe_data(source: str, refresh: bool = False) -> pd.DataFrame:
    """Uma fonte inteira (todos os indicadores, localidades e períodos).

    O arquivo Parquet fica no cache em disco para a versão corrente do
    catálogo e é conferido pelo SHA-256 publicado no catálogo.

    Parameters
    ----------
    source:
        Identificador da fonte, por exemplo ``"sidra_populacao_estimada"``
        (veja :func:`condepe_catalog`).
    refresh:
        Baixa de novo mesmo que haja cópia conferida em cache.

    Returns
    -------
    pandas.DataFrame
        As 15 colunas do formato longo do Observatório: ``cd_municipio_ibge``,
        ``nm_municipio``, ``ano``, ``mes``, ``indicador``, ``indicador_base``,
        ``valor``, ``unidade``, ``natureza``, ``id_fonte``, ``eixo``, ``tema``,
        ``assunto``, ``fonte_original``, ``arquivo_origem``. Séries mensais
        trazem o período em ``indicador`` (``"… [MM/AAAA]"``) e em ``mes``.
        ``attrs["citation"]`` traz a citação da fonte original, com o
        Observatório como organizador.
    """
    cat = _client.catalog_json(refresh=refresh)
    entry = _source_entry(source, cat)
    parquet = next((a for a in entry.get("arquivos", []) if a.get("formato") == "parquet"), None)
    if parquet is None:
        raise _client.CondepeError(f"Source {source!r} has no Parquet file in the catalogue.")
    path = _client.cached_file(
        parquet["caminho"], parquet["sha256"], cat["versao"], refresh=refresh
    )
    df = pq.read_table(path).to_pandas()
    df.attrs["version"] = cat["versao"]
    df.attrs["source"] = source
    df.attrs["citation"] = SOURCE_CITATION.format(
        fonte_original=entry.get("fonte_original", ""),
        id_fonte=source,
        version=version_text(cat["versao"]),
    )
    _msg.success(f"{source}: {len(df):,} observations (version {cat['versao']}).")
    return df


def condepe_indicators(source: str, refresh: bool = False) -> pd.DataFrame:
    """Indicadores de uma fonte, com unidade, cobertura e periodicidade.

    Parameters
    ----------
    source:
        Identificador da fonte (veja :func:`condepe_catalog`).
    refresh:
        Baixa a fonte de novo mesmo que haja cópia conferida em cache.

    Returns
    -------
    pandas.DataFrame
        Uma linha por ``indicador_base``, com ``unidade``, ``natureza``,
        ``mensal`` (série mensal), número de observações e de localidades, e
        primeiro e último ano.
    """
    df = condepe_data(source, refresh=refresh)
    out = (
        df.groupby("indicador_base", sort=True)
        .agg(
            unidade=("unidade", "first"),
            natureza=("natureza", "first"),
            mensal=("mes", lambda s: bool(s.notna().any())),
            observacoes=("valor", "size"),
            localidades=("cd_municipio_ibge", "nunique"),
            ano_inicio=("ano", "min"),
            ano_fim=("ano", "max"),
        )
        .reset_index()
    )
    out.attrs = dict(df.attrs)
    return out


def _check_indicator(indicator: object) -> list[str]:
    vals = [indicator] if isinstance(indicator, str) else _listar(indicator)
    if not vals or any(not isinstance(v, str) or not v for v in vals):
        raise ValueError(
            "`indicator` must be one or more non-empty strings; see condepe_indicators() "
            "for the values of `indicador_base`."
        )
    return vals  # type: ignore[return-value]


def _check_code(code: object) -> list[str] | None:
    """7 dígitos (município, ou ``2600000``) ou 2 dígitos (UF)."""
    if code is None:
        return None
    vals = [code] if isinstance(code, (str, int)) else _listar(code)
    textos = [str(v) for v in vals]
    ruim = not vals or any(
        isinstance(v, bool) or not isinstance(v, (str, int)) or not re.fullmatch(r"\d{7}|\d{2}", t)
        for v, t in zip(vals, textos)
    )
    if ruim:
        raise ValueError(
            "`code` must hold IBGE codes: 7 digits for a municipality, '26' for the State "
            f"(got {textos[:5]}). Codes with 6 digits (DATASUS style) and names are not "
            "accepted; see condepe_localities()."
        )
    return textos


def _check_years(years: object) -> list[int] | None:
    """Anos em números inteiros exatos."""
    if years is None:
        return None
    vals = [years] if isinstance(years, (int, float)) else _listar(years)
    ruim = not vals or any(
        isinstance(v, bool)
        or not isinstance(v, (int, float))
        or not math.isfinite(v)
        or int(v) != v
        or abs(v) > 9999
        for v in vals
    )
    if ruim:
        raise ValueError(f"`years` must be whole numbers, e.g. range(2020, 2026) (got {vals[:5]}).")
    return [int(v) for v in vals]


def _listar(x: object) -> list[Any]:
    try:
        return [v.item() if hasattr(v, "item") else v for v in x]  # type: ignore[union-attr]
    except TypeError:
        return [x]


def condepe_series(
    source: str,
    indicator: str | Iterable[str],
    code: str | Iterable[str] | None = None,
    years: int | Iterable[int] | None = None,
    refresh: bool = False,
) -> pd.DataFrame:
    """Série de um ou mais indicadores, filtrada por localidade e ano se pedido.

    Parameters
    ----------
    source:
        Identificador da fonte (veja :func:`condepe_catalog`).
    indicator:
        Um ou mais valores de ``indicador_base``, exatamente como listados por
        :func:`condepe_indicators`.
    code:
        Códigos IBGE: 7 dígitos para municípios, ``"26"`` para o Estado.
        ``None`` mantém todas as localidades.
    years:
        Um ano ou uma coleção de anos, em números inteiros; ``None`` mantém
        todos.
    refresh:
        Baixa a fonte de novo mesmo que haja cópia conferida em cache.

    Returns
    -------
    pandas.DataFrame
        As observações que atendem aos filtros, ordenadas por localidade, ano
        e mês. Filtro válido que não encontra observação devolve zero linhas
        com um aviso (:class:`CondepeWarning`).

    Raises
    ------
    ValueError
        Argumento malformado (código com 6 dígitos, nome no lugar do código,
        ano fracionário, indicador vazio) ou indicador que não existe na fonte.

    Notes
    -----
    Códigos especiais: além dos 185 municípios (7 dígitos) e de ``"26"``
    (Pernambuco), ``bcb_conjuntura`` traz ``"2600000"``, que não é um
    município: é o **Brasil** como indicador nacional de referência (IPCA,
    Selic, câmbio, IBC-Br). Quem seleciona Pernambuco com
    ``cd_municipio_ibge.str.startswith("26")`` leva essas linhas junto.
    """
    # Conferidos antes de qualquer download: filtro malformado não pode passar
    # por "sem dados".
    wanted = _check_indicator(indicator)
    codes = _check_code(code)
    ys = _check_years(years)
    df = condepe_data(source, refresh=refresh)
    missing = sorted(set(wanted) - set(df["indicador_base"].unique()))
    if missing:
        raise ValueError(
            f"Indicator(s) not in {source!r}: {missing}. See condepe_indicators({source!r})."
        )
    keep = df["indicador_base"].isin(wanted)
    if codes is not None:
        keep &= df["cd_municipio_ibge"].isin(codes)
    if ys is not None:
        keep &= df["ano"].isin(ys)
    out = df[keep].sort_values(["cd_municipio_ibge", "ano", "mes"], na_position="first")
    out = out.reset_index(drop=True)
    out.attrs = dict(df.attrs)
    if out.empty:
        # Aviso, e não mensagem: com set_verbose(False) a mensagem some.
        warnings.warn(
            f"No observations in {source!r} match these filters: the indicator exists, "
            "but not for the requested `code`/`years`.",
            _client.CondepeWarning,
            stacklevel=2,
        )
    return out


def condepe_localities(refresh: bool = False) -> pd.DataFrame:
    """Os 185 municípios de Pernambuco e o Estado, com código IBGE.

    Tirados da fonte de estimativas de população, que cobre todos os
    municípios (Fernando de Noronha incluído); o Estado (``"26"``) vem
    primeiro. O código ``"2600000"``, que aparece só em ``bcb_conjuntura``,
    não está aqui de propósito: é o Brasil como indicador nacional de
    referência (veja :func:`condepe_series`).

    Parameters
    ----------
    refresh:
        Baixa a fonte de novo mesmo que haja cópia conferida em cache.

    Returns
    -------
    pandas.DataFrame
        ``cd_municipio_ibge`` e ``nm_municipio``.
    """
    df = condepe_data("sidra_populacao_estimada", refresh=refresh)
    out = (
        df[["cd_municipio_ibge", "nm_municipio"]]
        .drop_duplicates()
        .sort_values("cd_municipio_ibge")
        .reset_index(drop=True)
    )
    if not (out["cd_municipio_ibge"] == "26").any():
        out = pd.concat(
            [pd.DataFrame({"cd_municipio_ibge": ["26"], "nm_municipio": ["Pernambuco"]}), out],
            ignore_index=True,
        )
    out.attrs = dict(df.attrs)
    return out


def _has_geometry(ref: dict[str, Any]) -> bool | None:
    """A referência tem geometria? (coluna ``geom`` declarada ou GeoJSON publicado)

    ``None`` quando o catálogo não descreve as colunas: aí só o arquivo diz.
    """
    colunas = {c.get("nome") for c in ref.get("colunas") or []}
    formatos = {a.get("formato") for a in ref.get("arquivos") or []}
    if "geom" in colunas or "geojson" in formatos:
        return True
    return False if colunas else None


def check_id(id: object, arg: str = "id") -> str:
    if not isinstance(id, str) or not id:
        raise ValueError(f"`{arg}` must be a single non-empty string; see condepe_references().")
    return id


def find_reference(cat: dict[str, Any], id: str) -> dict[str, Any] | None:
    return next((r for r in cat.get("referencias") or [] if r.get("id") == id), None)


def condepe_references(refresh: bool = False) -> pd.DataFrame:
    """Tabelas de referência publicadas pelo Observatório.

    As camadas geográficas (rodovias, hidrografia, terras indígenas, ...) e as
    tabelas de apoio sem geometria, como a Classificação Brasileira de
    Ocupações (``"cbo2002"``) e os dicionários dos cubos da RAIS.

    Parameters
    ----------
    refresh:
        Ignora o catálogo em cache e consulta o servidor.

    Returns
    -------
    pandas.DataFrame
        ``id``, ``descricao``, ``fonte_original``, ``linhas``, ``unidade``,
        ``geometria`` (se há geometria; ausente quando o catálogo não
        descreve as colunas da referência) e ``formatos`` (os formatos
        publicados, separados por vírgula). As com geometria são lidas com
        :func:`condepe_layer`; qualquer uma, com :func:`condepe_reference`.
    """
    cat = _client.catalog_json(refresh=refresh)
    df = pd.DataFrame(
        [
            {
                "id": r.get("id"),
                "descricao": r.get("descricao"),
                "fonte_original": r.get("fonte_original"),
                "linhas": r.get("linhas"),
                "unidade": r.get("unidade"),
                "geometria": _has_geometry(r),
                "formatos": ", ".join(str(a.get("formato")) for a in r.get("arquivos") or []),
            }
            for r in cat.get("referencias") or []
        ],
        columns=["id", "descricao", "fonte_original", "linhas", "unidade", "geometria", "formatos"],
    )
    df.attrs["version"] = cat["versao"]
    return df


def condepe_reference(id: str, refresh: bool = False) -> pd.DataFrame:
    """Uma tabela de referência, como ``DataFrame``.

    Parameters
    ----------
    id:
        Identificador da referência, como em ``condepe_references()["id"]``.
    refresh:
        Baixa de novo mesmo que haja cópia conferida em cache.

    Returns
    -------
    pandas.DataFrame
        As colunas publicadas, com ``.attrs["version"]``. Numa referência com
        geometria vêm só os atributos, sem a coluna de geometria: para o
        ``GeoDataFrame`` use :func:`condepe_layer`.

    Examples
    --------
    >>> condepe_reference("cbo2002")                             # doctest: +SKIP
    """
    check_id(id)
    cat = _client.catalog_json(refresh=refresh)
    ref = find_reference(cat, id)
    if ref is None:
        raise ValueError(f"Unknown reference {id!r}. See condepe_references().")
    arq = next((a for a in ref.get("arquivos") or [] if a.get("formato") == "parquet"), None)
    if arq is None:
        raise _client.CondepeError(f"Reference {id!r} has no Parquet file in the catalogue.")
    local = _client.cached_file(arq["caminho"], arq["sha256"], cat["versao"], refresh=refresh)
    tabela = pq.read_table(local)
    if "geom" in tabela.column_names:
        tabela = tabela.drop_columns(["geom"])
        _msg.step(f"{id!r} tem geometria: condepe_layer({id!r}) devolve o GeoDataFrame.")
    df = tabela.to_pandas()
    df.attrs["version"] = cat["versao"]
    return df


#: Colunas que :func:`condepe_add_labels` acrescenta (a 4ª vem de ``assunto`` da referência).
LABEL_COLUMNS = ("nome", "codigo", "medida", "assunto_indicador", "grupo", "chave_serie")


def condepe_add_labels(
    data: pd.DataFrame, source: str | None = None, refresh: bool = False
) -> pd.DataFrame:
    """Acrescenta o nome de exibição de cada indicador.

    Em várias fontes o ``indicador_base`` é um código da origem (conta
    contábil, quesito, coluna de planilha do INEP). O nome de exibição, o
    mesmo do portal do Observatório, diz o que ele é. Os nomes vêm da
    referência ``"indicadores"`` dos dados abertos, ligada por ``id_fonte`` e
    ``indicador_base``; o ``indicador_base`` não muda.

    Parameters
    ----------
    data:
        Tabela com a coluna ``indicador_base``: a saída de
        :func:`condepe_data`, :func:`condepe_series` ou
        :func:`condepe_indicators`.
    source:
        Identificador da fonte. Só é preciso quando ``data`` não tem a coluna
        ``id_fonte``, como a saída de :func:`condepe_indicators`.
    refresh:
        Baixa a referência de novo mesmo que haja cópia conferida em cache.

    Returns
    -------
    pandas.DataFrame
        Cópia de ``data`` com ``nome`` (igual ao ``indicador_base`` nas fontes
        sem regra própria e nos indicadores fora da referência), ``codigo``,
        ``medida``, ``assunto_indicador``, ``grupo`` e ``chave_serie`` (igual
        nas séries que o portal mostra juntas).

    Examples
    --------
    >>> ind = condepe_indicators("inep_esforco_docente")        # doctest: +SKIP
    >>> condepe_add_labels(ind, source="inep_esforco_docente")  # doctest: +SKIP
    """
    if not isinstance(data, pd.DataFrame) or "indicador_base" not in data.columns:
        raise ValueError("`data` must be a DataFrame with the column `indicador_base`.")
    if source is None:
        if "id_fonte" not in data.columns:
            raise ValueError("`data` has no `id_fonte` column: pass the source id in `source`.")
        fonte = data["id_fonte"].astype(str)
    else:
        check_id(source, "source")
        fonte = pd.Series(source, index=data.index)
    repetidas = [c for c in LABEL_COLUMNS if c in data.columns]
    if repetidas:
        raise ValueError(f"`data` already has {repetidas}: labels were added before.")
    ref = condepe_reference("indicadores", refresh=refresh).rename(
        columns={"assunto": "assunto_indicador"}
    )
    for coluna in LABEL_COLUMNS:
        if coluna not in ref.columns:
            ref[coluna] = None
    ref = ref.drop_duplicates(["id_fonte", "indicador_base"]).set_index(
        ["id_fonte", "indicador_base"]
    )
    chaves = pd.MultiIndex.from_arrays([fonte, data["indicador_base"].astype(str)])
    out = data.copy()
    for coluna in LABEL_COLUMNS:
        out[coluna] = ref[coluna].reindex(chaves).to_numpy()
    out["nome"] = out["nome"].where(out["nome"].notna(), out["indicador_base"])
    out.attrs = dict(data.attrs)
    return out


#: Identificador da tabela de estabelecimentos de saúde nos dados abertos.
HEALTH_FACILITIES = "estabelecimentos_saude"


def condepe_health_facilities(
    code: str | Iterable[str] | None = None,
    hospitals: bool = False,
    active: bool = True,
    refresh: bool = False,
) -> pd.DataFrame:
    """Estabelecimentos de saúde de Pernambuco, um por linha (cadastro do CNES).

    A competência mais recente do Cadastro Nacional de Estabelecimentos de
    Saúde: endereço, tipo, natureza jurídica, atendimento pelo SUS, leitos,
    equipamentos, serviços, equipes, vínculos e coordenada.

    Telefone e e-mail só vêm preenchidos nos estabelecimentos de órgãos
    públicos. Nome de pessoa não é publicado: o consultório de pessoa
    física vem sem ``nome_fantasia`` e sem ``razao_social``, e a empresa
    individual vem sem ``razao_social``. Vale a partir da versão
    ``2026-12-22_150632`` dos dados.

    Parameters
    ----------
    code:
        Código IBGE (7 dígitos) de um ou mais municípios. ``None`` traz todos.
    hospitals:
        ``True`` deixa só hospital geral, hospital especializado e
        hospital/dia (coluna ``hospital``).
    active:
        ``True`` (padrão) deixa só os estabelecimentos ativos; ``False``
        inclui os desativados.
    refresh:
        Baixa de novo mesmo que haja cópia conferida em cache.

    Returns
    -------
    pandas.DataFrame
        As colunas publicadas, descritas no catálogo dos dados abertos, com
        ``.attrs["version"]``. ``latitude`` e ``longitude`` só devem ir para
        mapa quando ``situacao_coordenada == "confere"``.

    Examples
    --------
    >>> condepe_health_facilities(hospitals=True)                # doctest: +SKIP
    >>> condepe_health_facilities(code="2611606", active=False)  # doctest: +SKIP
    """
    codes = _check_code(code)
    for nome, valor in (("hospitals", hospitals), ("active", active)):
        if not isinstance(valor, bool):
            raise ValueError(f"`{nome}` must be True or False.")
    try:
        df = condepe_reference(HEALTH_FACILITIES, refresh=refresh)
    except ValueError as e:
        raise _client.CondepeError(
            "A tabela de estabelecimentos de saúde não está na versão publicada dos dados."
        ) from e
    keep = pd.Series(True, index=df.index)
    if codes is not None:
        keep &= df["cd_municipio_ibge"].isin(codes)
    if hospitals:
        keep &= df["hospital"].astype(bool)
    if active:
        keep &= df["ativo"].astype(bool)
    out = df.loc[keep].reset_index(drop=True)
    out.attrs["version"] = df.attrs.get("version")
    if codes is not None and out.empty:
        warnings.warn(
            "No health facility for the requested `code` with these filters.", stacklevel=2
        )
    return out
