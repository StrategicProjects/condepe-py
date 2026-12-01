"""Malhas e regionalizações, com o manifesto e o GeoJSON servidos por ``responses``."""

from __future__ import annotations

import hashlib
import json

import pandas as pd
import pytest
import responses

import condepe
from condepe import _client
from condepe.geo import MALHA_URL

gpd = pytest.importorskip("geopandas")


def _quadrado(x: float, y: float) -> dict:
    return {
        "type": "Polygon",
        "coordinates": [[[x, y], [x + 0.1, y], [x + 0.1, y - 0.1], [x, y - 0.1], [x, y]]],
    }


GEOJSON = json.dumps(
    {
        "type": "FeatureCollection",
        "features": [
            # Recife e Olinda vizinhos (mesma RD), Noronha longe
            {
                "type": "Feature",
                "properties": {"cod_munici": "2611606", "nom_munici": "Recife"},
                "geometry": _quadrado(-35.0, -8.0),
            },
            {
                "type": "Feature",
                "properties": {"cod_munici": "2609600", "nom_munici": "Olinda"},
                "geometry": _quadrado(-34.9, -8.0),
            },
            {
                "type": "Feature",
                "properties": {"cod_munici": "2605459", "nom_munici": "Fernando de Noronha"},
                "geometry": _quadrado(-32.4, -3.8),
            },
        ],
    }
).encode()


@pytest.fixture(autouse=True)
def _ambiente(tmp_path, monkeypatch):
    monkeypatch.setenv("CONDEPE_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(_client.time, "sleep", lambda s: None)
    condepe.set_verbose(False)


def _servir(sha: str | None = None) -> None:
    manifesto = {
        "atual": "2025-v3",
        "versoes": [
            {
                "id": "2025-v3",
                "formatos": [
                    {
                        "tipo": "geojson",
                        "arquivo": "malha.geojson",
                        "sha256": sha or hashlib.sha256(GEOJSON).hexdigest(),
                    }
                ],
            }
        ],
    }
    responses.add(responses.GET, f"{MALHA_URL}/manifest.json", json=manifesto)
    responses.add(responses.GET, f"{MALHA_URL}/2025-v3/malha.geojson", body=GEOJSON)


@responses.activate
def test_geometry_condepe_cache_and_noronha():
    _servir()
    m = condepe.condepe_geometry()
    assert list(m["cd_municipio_ibge"]) == ["2605459", "2609600", "2611606"]
    assert m.attrs["version"] == "2025-v3"
    n = len(responses.calls)
    sem = condepe.condepe_geometry(noronha=False)
    assert "2605459" not in set(sem["cd_municipio_ibge"])
    assert len(responses.calls) == n  # manifesto e GeoJSON vêm do cache


@responses.activate
def test_geometry_integrity():
    _servir(sha="0" * 64)
    with pytest.raises(condepe.IntegrityError):
        condepe.condepe_geometry()


@responses.activate
def test_dissolve_by_region():
    _servir()
    g = condepe.condepe_geometry("rd", noronha=False)
    assert list(g["regiao"]) == ["Região Metropolitana do Recife"]
    assert g["n_municipios"].tolist() == [2]
    assert g.geometry.iloc[0].geom_type == "Polygon"  # vizinhos viram um polígono só
    assert g.attrs["level"] == "rd"


@responses.activate
def test_add_geometry_by_code_and_region():
    _servir()
    d = pd.DataFrame(
        {"cd_municipio_ibge": ["2611606", "26"], "nm_municipio": ["x", "PE"], "valor": [1.0, 2.0]}
    )
    mp = condepe.condepe_add_geometry(d)
    assert "26" not in set(mp["cd_municipio_ibge"])
    assert mp.loc[mp["cd_municipio_ibge"] == "2611606", "valor"].item() == 1.0
    assert mp.loc[mp["cd_municipio_ibge"] == "2609600", "valor"].isna().all()
    assert len(condepe.condepe_add_geometry(d, how="inner")) == 1
    r = condepe.condepe_add_geometry(
        pd.DataFrame({"regiao": ["Região Metropolitana do Recife"], "valor": [3.0]}),
        level="rd",
        noronha=False,
    )
    assert r["valor"].tolist() == [3.0]
    with pytest.raises(ValueError):
        condepe.condepe_add_geometry(pd.DataFrame({"x": [1]}))


@responses.activate
def test_cached_mesh_works_offline(monkeypatch):
    _servir()
    m = condepe.condepe_geometry()
    responses.reset()  # daqui em diante, sem rede: toda requisição falha
    assert list(condepe.condepe_geometry()["cd_municipio_ibge"]) == list(m["cd_municipio_ibge"])
    monkeypatch.setattr(_client, "_CATALOG_MAX_AGE", 0)  # manifesto vencido
    off = condepe.condepe_geometry()
    assert len(off) == 3 and off.attrs["version"] == "2025-v3"
    assert len(condepe.condepe_geometry(refresh=True)) == 3
    assert "malha" in _client._registry()


@responses.activate
def test_no_network_and_no_cached_mesh_is_an_http_error():
    with pytest.raises(condepe.HttpError):
        condepe.condepe_geometry()


@responses.activate
def test_a_new_manifest_is_only_promoted_once_its_mesh_is_cached():
    _servir()
    a = condepe.condepe_geometry()
    responses.reset()
    manifesto_b = {
        "corrente": "2099-v9",
        "versoes": [
            {
                "id": "2099-v9",
                "formatos": [{"tipo": "geojson", "arquivo": "b.geojson", "sha256": "a" * 64}],
            }
        ],
    }
    responses.add(responses.GET, f"{MALHA_URL}/manifest.json", json=manifesto_b)
    responses.add(responses.GET, f"{MALHA_URL}/2099-v9/b.geojson", status=503)
    b = condepe.condepe_geometry(refresh=True)  # a malha da edição nova não baixa
    assert b.attrs["version"] == "2025-v3" and len(b) == len(a)
    responses.reset()  # sem rede: o manifesto guardado continua sendo o da edição A
    assert condepe.condepe_geometry().attrs["version"] == "2025-v3"


@responses.activate
def test_add_geometry_keeps_the_data_version_for_the_citation():
    _servir()
    dados = pd.DataFrame(
        {
            "cd_municipio_ibge": ["2611606"],
            "id_fonte": ["f"],
            "fonte_original": ["IBGE"],
            "valor": [1.0],
        }
    )
    dados.attrs["version"] = "2026-11-05_171049"
    mp = condepe.condepe_add_geometry(dados, how="inner")
    assert mp.attrs["version"] == "2026-11-05_171049"
    assert mp.attrs["geometry_version"] == "2025-v3"
    assert "2026-11-05_171049" in condepe.condepe_cite(mp).iloc[0]
