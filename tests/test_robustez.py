"""Cache que não apaga o que não é do pacote, argumentos conferidos, citação sem
versão inventada, referências sem geometria e malha sem rede."""

from __future__ import annotations

import hashlib
import json
import warnings

import pandas as pd
import pytest
import responses

import condepe
from condepe import _client

from test_condepe import CANON, MIRROR, PARQUET, PATH, VERSION, _catalog, _servir

MARCA = ".condepe-cache"


@pytest.fixture(autouse=True)
def _ambiente(tmp_path, monkeypatch):
    monkeypatch.setenv("CONDEPE_URL", CANON)
    monkeypatch.setenv("CONDEPE_MIRROR_URL", MIRROR)
    monkeypatch.setenv("CONDEPE_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(_client.time, "sleep", lambda s: None)
    condepe.set_verbose(False)


def _notas():
    d = condepe.condepe_cache_dir()
    (d / "relatorio").mkdir(parents=True)
    (d / "relatorio" / "notas.txt").write_text("x")
    return d / "relatorio" / "notas.txt"


@responses.activate
def test_prune_does_not_touch_what_the_package_did_not_create():
    notas = _notas()
    alheia = condepe.condepe_cache_dir() / "2020-01-01_000000"  # parece versão, mas não é nossa
    alheia.mkdir()
    _servir(CANON)
    condepe.condepe_data("sidra_populacao_estimada")
    assert notas.exists() and alheia.exists()
    assert set(_client._registry()) == {"catalogo.json", VERSION}


@responses.activate
def test_superseded_version_is_pruned_and_clear_keeps_to_the_registry():
    notas = _notas()
    d = condepe.condepe_cache_dir()
    _client.register("2026-10-01_000000")  # cria e registra a pasta
    _servir(CANON)
    condepe.condepe_data("sidra_populacao_estimada")
    assert not (d / "2026-10-01_000000").exists()
    assert "2026-10-01_000000" not in _client._registry()
    condepe.condepe_cache_clear()
    assert notas.exists()
    assert not (d / "catalogo.json").exists() and not (d / VERSION).exists()
    assert _client._registry() is None


def test_clear_refuses_a_folder_without_the_registry():
    notas = _notas()
    with pytest.warns(condepe.CondepeWarning):
        condepe.condepe_cache_clear()
    assert notas.exists()


@responses.activate
def test_cache_from_the_previous_release_is_reused():
    _servir(CANON)
    condepe.condepe_data("sidra_populacao_estimada")
    (condepe.condepe_cache_dir() / MARCA).unlink()  # como a 0.1.6 deixava
    n = len(responses.calls)
    assert len(condepe.condepe_data("sidra_populacao_estimada")) == 4
    assert len(responses.calls) == n
    # numa pasta escolhida pelo usuário, a pasta que já existia não vira do
    # pacote: é usada, mas não registrada; o catálogo, que o pacote regrava, sim
    assert _client._registry() == ["catalogo.json"]
    condepe.condepe_cache_clear()
    d = condepe.condepe_cache_dir()
    assert not (d / "catalogo.json").exists() and (d / VERSION).exists()


@responses.activate
def test_corrupt_cached_catalogue_is_discarded():
    _servir(CANON)
    condepe.condepe_catalog()
    (condepe.condepe_cache_dir() / "catalogo.json").write_text("{corrupt json")
    assert len(condepe.condepe_catalog()) == 1


@responses.activate
def test_corrupt_catalogue_offline_is_an_http_error_not_a_json_error():
    (condepe.condepe_cache_dir()).mkdir(parents=True)
    (condepe.condepe_cache_dir() / "catalogo.json").write_text("{corrupt json")
    with pytest.raises(condepe.HttpError):
        condepe.condepe_catalog()


@responses.activate
@pytest.mark.parametrize(
    ("caminho", "versao"),
    [
        ("../fora.parquet", "v1"),
        ("a/../../fora.parquet", "v1"),
        ("/etc/fora", "v1"),
        ("a\\..\\fora", "v1"),
        ("C:/fora", "v1"),
        ("a//b", "v1"),
        ("", "v1"),
        ("a/b.parquet", ".."),
        ("a/b.parquet", "v/1"),
        ("a/b.parquet", ""),
    ],
)
def test_unsafe_paths_are_refused_before_any_request(caminho, versao):
    with pytest.raises(condepe.IntegrityError):
        _client.cached_file(caminho, "x", versao)
    assert len(responses.calls) == 0
    assert not condepe.condepe_cache_dir().exists()


@responses.activate
def test_series_checks_arguments_before_downloading():
    _servir(CANON)
    s = lambda *a, **k: condepe.condepe_series("sidra_populacao_estimada", *a, **k)  # noqa: E731
    ind = "Pop"
    for ruim in ([], "", [None], None):
        with pytest.raises(ValueError, match="indicator"):
            s(ruim)
    for ruim in ("261160", "Recife", [None], 2611606.0, True):
        with pytest.raises(ValueError, match="code"):
            s(ind, code=ruim)
    for ruim in (2024.9, "2024", [2024, None], True):
        with pytest.raises(ValueError, match="years"):
            s(ind, years=ruim)
    assert len(responses.calls) == 0
    assert len(s(ind, code=2611606, years=2025.0)) == 1
    assert len(s(ind, code="26")) == 1
    with pytest.warns(condepe.CondepeWarning):
        assert len(s(ind, code="2611606", years=range(1990, 1992))) == 0


def _com_referencias() -> dict:
    cat = _catalog()
    sha = hashlib.sha256(PARQUET).hexdigest()
    cat["referencias"] = [
        {
            "id": "cbo2002",
            "descricao": "Ocupações",
            "fonte_original": "MTE",
            "linhas": 4,
            "unidade": "ocupações",
            "colunas": [{"nome": "cd_ocupacao"}],
            "arquivos": [
                {"caminho": "referencia/cbo2002.parquet", "formato": "parquet", "sha256": sha},
                {"caminho": "referencia/cbo2002.csv", "formato": "csv", "sha256": "x"},
            ],
        },
        {
            "id": "rodovias",
            "descricao": "Rodovias",
            "linhas": 3,
            "colunas": [{"nome": "geom"}],
            "arquivos": [
                {"caminho": "referencia/rodovias.parquet", "formato": "parquet", "sha256": sha}
            ],
        },
    ]
    return cat


@responses.activate
def test_references_can_be_listed_and_read():
    responses.add(responses.GET, f"{CANON}/catalogo.json", json=_com_referencias())
    responses.add(responses.GET, f"{CANON}/referencia/cbo2002.parquet", body=PARQUET)
    refs = condepe.condepe_references()
    assert list(refs["id"]) == ["cbo2002", "rodovias"]
    assert list(refs["geometria"]) == [False, True]
    assert refs.loc[0, "formatos"] == "parquet, csv"
    assert refs.attrs["version"] == VERSION
    cbo = condepe.condepe_reference("cbo2002")
    assert len(cbo) == 4 and cbo.attrs["version"] == VERSION
    with pytest.raises(ValueError):
        condepe.condepe_reference("nao_existe")
    with pytest.raises(ValueError):
        condepe.condepe_reference("")


@responses.activate
def test_layer_checks_the_id_and_refuses_a_table_without_geometry():
    pytest.importorskip("geopandas")
    responses.add(responses.GET, f"{CANON}/catalogo.json", json=_com_referencias())
    for ruim in ("", None, ["rodovias", "cbo2002"]):
        with pytest.raises(ValueError, match="id"):
            condepe.condepe_layer(ruim)
    assert len(responses.calls) == 0
    with pytest.raises(condepe.CondepeError, match="sem geometria"):
        condepe.condepe_layer("cbo2002")
    assert len(responses.calls) == 1  # só o catálogo: nenhum download


@responses.activate
def test_cite_does_not_invent_the_version():
    _servir(CANON)
    df = condepe.condepe_data("sidra_populacao_estimada")
    sem = df.copy()
    sem.attrs = {}
    n = len(responses.calls)
    with pytest.warns(condepe.CondepeWarning):
        cit = condepe.condepe_cite(sem).iloc[0]
    assert "versão não registrada" in cit and VERSION not in cit
    assert "versões v1 e v2" in condepe.condepe_cite(df, version=["v1", "v2"]).iloc[0]
    with pytest.raises(ValueError, match="id_fonte"):
        condepe.condepe_cite(pd.DataFrame({"id_fonte": [None], "fonte_original": [None]}))
    with pytest.raises(ValueError, match="version"):
        condepe.condepe_cite(df, version="")
    assert len(condepe.condepe_cite([])) == 0
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert VERSION in condepe.condepe_cite(df).iloc[0]
    assert len(responses.calls) == n  # nada disso consulta o catálogo


def test_ibge_mesh_is_only_cached_when_it_has_the_185_municipalities():
    from condepe.geo import _conferir_malha_ibge

    quadrado = {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]]}

    def colecao(cods, geometria=True):
        feicoes = [
            {"properties": {"codarea": c}, "geometry": quadrado if geometria else None}
            for c in cods
        ]
        return json.dumps({"type": "FeatureCollection", "features": feicoes}).encode()

    cods = list(condepe.condepe_regions(offline=True)["cd_municipio_ibge"])
    _conferir_malha_ibge(colecao(cods))
    ruins = (
        b"<html>erro</html>",
        colecao([]),
        colecao([f"26{i:05d}" for i in range(1, 186)]),  # 185 códigos inventados
        colecao(cods, geometria=False),
        colecao(cods[1:]),
    )
    for ruim in ruins:
        with pytest.raises(condepe.IntegrityError):
            _conferir_malha_ibge(ruim)


@responses.activate
def test_health_facilities_filters_by_municipality_hospital_and_status():
    import io

    buf = io.BytesIO()
    pd.DataFrame(
        {
            "cnes": ["0000001", "0000002", "0000003", "0000004"],
            "cd_municipio_ibge": ["2611606", "2611606", "2604106", "2604106"],
            "hospital": [True, False, True, True],
            "ativo": [True, True, True, False],
        }
    ).to_parquet(buf)
    raw = buf.getvalue()
    cat = _catalog()
    cat["referencias"] = [
        {
            "id": "estabelecimentos_saude",
            "colunas": [{"nome": "cnes"}],
            "arquivos": [
                {
                    "caminho": "referencia/estabelecimentos_saude.parquet",
                    "formato": "parquet",
                    "sha256": hashlib.sha256(raw).hexdigest(),
                }
            ],
        }
    ]
    responses.add(responses.GET, f"{CANON}/catalogo.json", json=cat)
    responses.add(responses.GET, f"{CANON}/referencia/estabelecimentos_saude.parquet", body=raw)
    todos = condepe.condepe_health_facilities()
    assert list(todos["cnes"]) == ["0000001", "0000002", "0000003"]
    assert todos.attrs["version"] == VERSION
    assert len(condepe.condepe_health_facilities(active=False)) == 4
    assert list(condepe.condepe_health_facilities(hospitals=True)["cnes"]) == [
        "0000001",
        "0000003",
    ]
    assert list(condepe.condepe_health_facilities(code="2604106")["cnes"]) == ["0000003"]
    with pytest.warns(UserWarning):
        assert condepe.condepe_health_facilities(code="2600054").empty
    with pytest.raises(ValueError):
        condepe.condepe_health_facilities(hospitals="sim")
    with pytest.raises(ValueError):
        condepe.condepe_health_facilities(code="261160")


@responses.activate
def test_health_facilities_absent_from_the_catalogue_says_so():
    responses.add(responses.GET, f"{CANON}/catalogo.json", json=_catalog())
    with pytest.raises(_client.CondepeError, match="estabelecimentos"):
        condepe.condepe_health_facilities()


@responses.activate
def test_add_labels_joins_the_display_name_by_source_and_indicator():
    import io

    buf = io.BytesIO()
    pd.DataFrame(
        {
            "id_fonte": ["sidra_populacao_estimada", "outra_fonte"],
            "indicador_base": ["Pop", "Pop"],
            "nome": ["População residente estimada", "Outro nome"],
            "codigo": ["93", None],
            "medida": ["População", None],
            "assunto": ["Estimativas", None],
            "grupo": [None, None],
            "chave_serie": ["pop", None],
        }
    ).to_parquet(buf)
    raw = buf.getvalue()
    cat = _catalog()
    cat["referencias"] = [
        {
            "id": "indicadores",
            "colunas": [{"nome": "indicador_base"}],
            "arquivos": [
                {
                    "caminho": "referencia/indicadores.parquet",
                    "formato": "parquet",
                    "sha256": hashlib.sha256(raw).hexdigest(),
                }
            ],
        }
    ]
    responses.add(responses.GET, f"{CANON}/catalogo.json", json=cat)
    responses.add(responses.GET, f"{CANON}/{PATH}", body=PARQUET)
    responses.add(responses.GET, f"{CANON}/referencia/indicadores.parquet", body=raw)
    df = condepe.condepe_data("sidra_populacao_estimada")
    out = condepe.condepe_add_labels(df)
    assert len(out) == len(df)
    assert set(out["nome"]) == {"População residente estimada"}
    assert set(out["assunto_indicador"]) == {"Estimativas"}
    assert set(out["assunto"]) == {"Demografia"}  # a coluna da fonte não é trocada
    assert out.attrs["version"] == VERSION
    assert "nome" not in df.columns  # a tabela de entrada não muda
    ind = condepe.condepe_indicators("sidra_populacao_estimada")
    assert list(condepe.condepe_add_labels(ind, source="sidra_populacao_estimada")["codigo"]) == [
        "93"
    ]
    fora = condepe.condepe_add_labels(ind.assign(indicador_base="Não existe"), source="x")
    assert list(fora["nome"]) == ["Não existe"]
    with pytest.raises(ValueError, match="source"):
        condepe.condepe_add_labels(ind)
    with pytest.raises(ValueError, match="already"):
        condepe.condepe_add_labels(out)
    with pytest.raises(ValueError, match="indicador_base"):
        condepe.condepe_add_labels(pd.DataFrame({"x": [1]}))
