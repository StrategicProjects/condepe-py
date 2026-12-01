"""Achados da revisão de código da 0.1.7: um teste por defeito confirmado."""

from __future__ import annotations

import hashlib
import os

import pandas as pd
import pytest
import responses

import condepe
from condepe import _client

from test_condepe import CANON, MIRROR, PARQUET, PATH, VERSION, _catalog, _servir


@pytest.fixture(autouse=True)
def _ambiente(tmp_path, monkeypatch):
    monkeypatch.setenv("CONDEPE_URL", CANON)
    monkeypatch.setenv("CONDEPE_MIRROR_URL", MIRROR)
    monkeypatch.setenv("CONDEPE_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(_client.time, "sleep", lambda s: None)
    condepe.set_verbose(False)


@responses.activate
def test_a_preexisting_folder_does_not_become_the_packages():
    d = condepe.condepe_cache_dir()
    for nome in (VERSION, "malha"):
        (d / nome).mkdir(parents=True)
        (d / nome / "notas.txt").write_text("x")
    _servir(CANON)
    condepe.condepe_data("sidra_populacao_estimada")
    assert _client._registry() == ["catalogo.json"]
    condepe.condepe_cache_clear()
    assert (d / VERSION / "notas.txt").exists() and (d / "malha" / "notas.txt").exists()


@responses.activate
def test_prune_only_removes_versions_older_than_the_current_one():
    d = condepe.condepe_cache_dir()
    _client.register("2026-12-31_000000")  # outra sessão já baixou a versão nova
    _client.register("2026-10-01_000000")
    _servir(CANON)
    condepe.condepe_data("sidra_populacao_estimada")  # esta sessão ainda está na VERSION
    assert (d / "2026-12-31_000000").exists() and not (d / "2026-10-01_000000").exists()
    assert set(_client._registry()) == {"catalogo.json", "2026-12-31_000000", VERSION}


def test_wildcards_are_not_path_components():
    assert not any(_client._is_component(n) for n in ("*", "a?", "x[1]"))
    with pytest.raises(condepe.IntegrityError):
        _client.cached_file("a/b.parquet", "x", "*")


@responses.activate
@pytest.mark.skipif(os.name == "nt", reason="link simbólico exige privilégio no Windows")
def test_a_link_inside_the_cache_pointing_outside_is_refused(tmp_path):
    fora = tmp_path / "fora"
    fora.mkdir()
    d = condepe.condepe_cache_dir()
    (d / VERSION).mkdir(parents=True)
    (d / VERSION / "sidra_populacao_estimada").symlink_to(fora, target_is_directory=True)
    _servir(CANON)
    with pytest.raises(condepe.IntegrityError):
        condepe.condepe_data("sidra_populacao_estimada")
    assert not any(fora.iterdir())


@responses.activate
def test_a_structurally_invalid_catalogue_is_refused_and_does_not_replace_the_cache():
    assert not _client.valid_catalog({"versao": "v1", "fontes": [1]})
    assert not _client.valid_catalog(
        {"versao": "v1", "fontes": [{"id_fonte": "a"}], "referencias": ["x"]}
    )
    _servir(CANON)
    condepe.condepe_catalog()
    arq = condepe.condepe_cache_dir() / "catalogo.json"
    bom = arq.read_bytes()
    responses.reset()
    for base in (CANON, MIRROR):
        responses.add(responses.GET, f"{base}/catalogo.json", json={"versao": "v1", "fontes": [1]})
    with pytest.raises(condepe.CondepeError, match="Unexpected catalogue format"):
        condepe.condepe_catalog(refresh=True)
    assert arq.read_bytes() == bom
    arq.write_text('{"versao": "v1", "fontes": [1]}')  # no cache, vale como ausente
    responses.reset()
    _servir(CANON)
    assert list(condepe.condepe_catalog()["id_fonte"]) == ["sidra_populacao_estimada"]


@responses.activate
def test_a_file_gone_from_the_current_tree_is_read_from_its_version():
    responses.add(responses.GET, f"{CANON}/catalogo.json", json=_catalog())
    for base in (CANON, MIRROR):
        responses.add(responses.GET, f"{base}/{PATH}", status=404)
    responses.add(responses.GET, f"https://canon.test/{VERSION}/{PATH}", body=PARQUET)
    assert len(condepe.condepe_data("sidra_populacao_estimada")) == 4


@responses.activate
def test_years_out_of_range_and_fractional_codes_are_errors():
    _servir(CANON)
    for ruim in (float("inf"), float("nan"), 2**31, [2024, float("inf")]):
        with pytest.raises(ValueError, match="years"):
            condepe.condepe_series("sidra_populacao_estimada", "Pop", years=ruim)
    with pytest.raises(ValueError, match="code"):
        condepe.condepe_series("sidra_populacao_estimada", "Pop", code=2611606.1)
    assert len(responses.calls) == 0


@responses.activate
def test_a_reference_without_the_column_list_is_still_readable():
    gpd = pytest.importorskip("geopandas")
    import io

    from shapely.geometry import Point

    buf = io.BytesIO()
    gpd.GeoDataFrame({"nome": ["a"]}, geometry=[Point(-35, -8)], crs="EPSG:4326").rename_geometry(
        "geom"
    ).to_parquet(buf)
    raw = buf.getvalue()
    cat = _catalog()
    cat["referencias"] = [
        {
            "id": "antiga",
            "arquivos": [
                {
                    "caminho": "referencia/antiga.parquet",
                    "formato": "parquet",
                    "sha256": hashlib.sha256(raw).hexdigest(),
                }
            ],
        }
    ]
    responses.add(responses.GET, f"{CANON}/catalogo.json", json=cat)
    responses.add(responses.GET, f"{CANON}/referencia/antiga.parquet", body=raw)
    assert pd.isna(condepe.condepe_references()["geometria"].iloc[0])
    assert len(condepe.condepe_layer("antiga")) == 1
