#!/usr/bin/env python3
"""
Gera playlist M3U otimizada para SS IPTV a partir dos canais BR do Famelack.
- Atualiza a cada execução (recomendado: GitHub Actions a cada 6h)
- Mantém canais ativos
- Remove inativos somente após 6 falhas consecutivas
- Adiciona canais novos automaticamente
- Agrupa por categorias do site
"""

from __future__ import annotations

import json
import os
import ssl
import time
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
BASE_DATA = "https://raw.githubusercontent.com/famelack/famelack-data/main/tv"
STATE_FILE = Path("state.json")
PLAYLIST_FILE = Path("playlist.m3u")
CHANNELS_JSON = Path("channels.json")
MAX_INACTIVE_COUNT = 6
CHECK_TIMEOUT = 12
MAX_WORKERS = 20
USER_AGENT = "Mozilla/5.0 (SSIPTV; Famelack-BR-M3U)"

CAT_NAMES = {
    "animation": "Animação",
    "auto": "Automóveis",
    "business": "Negócios",
    "classic": "Clássicos",
    "comedy": "Comédia",
    "cooking": "Culinária",
    "culture": "Cultura",
    "documentary": "Documentários",
    "education": "Educação",
    "entertainment": "Entretenimento",
    "family": "Família",
    "general": "Geral",
    "interactive": "Interativo",
    "kids": "Infantil",
    "legislative": "Legislativo",
    "lifestyle": "Lifestyle",
    "movies": "Filmes",
    "music": "Música",
    "news": "Notícias",
    "outdoor": "Outdoor",
    "public": "Público",
    "relax": "Relax",
    "religious": "Religioso",
    "science": "Ciência",
    "series": "Séries",
    "shop": "Compras",
    "show": "Shows",
    "sports": "Esportes",
    "top-news": "Principais Notícias",
    "travel": "Viagem",
    "weather": "Clima",
}

CATEGORY_FILES = list(CAT_NAMES.keys())

SSL_CTX = ssl.create_default_context()


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------
def fetch_json(url: str) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, context=SSL_CTX, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def check_stream(url: str) -> bool:
    """Retorna True se o link parece tocável (HLS / vídeo)."""
    try:
        req = urllib.request.Request(
            url,
            method="GET",
            headers={"User-Agent": USER_AGENT, "Accept": "*/*"},
        )
        with urllib.request.urlopen(req, context=SSL_CTX, timeout=CHECK_TIMEOUT) as resp:
            data = resp.read(2048)
            ct = (resp.headers.get("Content-Type") or "").lower()
            if resp.status != 200:
                return False
            if b"#EXTM3U" in data:
                return True
            if any(x in ct for x in ("mpegurl", "video", "octet-stream", "application/x-mpeg")):
                return True
            return len(data) > 80
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------
def load_br_channels() -> list[dict]:
    return fetch_json(f"{BASE_DATA}/countries/br.json")


def load_category_map() -> dict[str, list[str]]:
    """nanoid -> lista de slugs de categoria."""
    mapping: dict[str, list[str]] = defaultdict(list)
    for slug in CATEGORY_FILES:
        try:
            data = fetch_json(f"{BASE_DATA}/categories/{slug}.json")
            for ch in data:
                if ch.get("country") == "br":
                    mapping[ch["nanoid"]].append(slug)
        except Exception as e:
            print(f"[warn] categoria {slug}: {e}")
    return mapping


def pick_url(sources: dict) -> tuple[str | None, str | None]:
    """Prefere stream direto; YouTube só se não houver alternativa."""
    streams = sources.get("streams") or []
    if streams:
        return streams[0], "stream"
    youtube = sources.get("youtube") or []
    if youtube:
        yt = youtube[0]
        if "embed/" in yt:
            vid = yt.split("embed/")[-1].split("?")[0].split("/")[0]
            return f"https://www.youtube.com/watch?v={vid}", "youtube"
        return yt, "youtube"
    return None, None


def build_current_catalog() -> dict[str, dict]:
    """Retorna dict nanoid -> canal com metadados."""
    br = load_br_channels()
    cat_map = load_category_map()
    catalog: dict[str, dict] = {}
    for ch in br:
        url, kind = pick_url(ch.get("sources") or {})
        if not url:
            continue
        # Pula YouTube por padrão (SS IPTV raramente toca embeds)
        if kind == "youtube":
            continue
        nanoid = ch["nanoid"]
        cats = cat_map.get(nanoid) or ["general"]
        primary = cats[0]
        catalog[nanoid] = {
            "nanoid": nanoid,
            "name": ch["name"].strip(),
            "url": url,
            "kind": kind,
            "category": CAT_NAMES.get(primary, primary.title()),
            "category_slug": primary,
            "isGeoBlocked": bool(ch.get("isGeoBlocked")),
            "languages": ch.get("languages") or [],
        }
    return catalog


# ---------------------------------------------------------------------------
# State (persistência de canais inativos)
# ---------------------------------------------------------------------------
def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"channels": {}, "last_update": None, "update_count": 0}


def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def merge_and_check(catalog: dict[str, dict], state: dict) -> list[dict]:
    """
    - Adiciona novos
    - Testa links
    - Incrementa contador de inativos
    - Remove só após MAX_INACTIVE_COUNT falhas
    - Mantém ativos (reseta contador)
    """
    prev = state.get("channels") or {}
    now = datetime.now(timezone.utc).isoformat()
    results: list[dict] = []

    # 1) Canais que ainda existem no catálogo oficial
    to_check: list[tuple[str, dict]] = []
    for nanoid, ch in catalog.items():
        old = prev.get(nanoid) or {}
        entry = {
            **ch,
            "inactive_count": int(old.get("inactive_count") or 0),
            "first_seen": old.get("first_seen") or now,
            "last_seen": now,
            "last_ok": old.get("last_ok"),
            "active": True,
        }
        to_check.append((nanoid, entry))

    print(f"Verificando {len(to_check)} streams...")
    t0 = time.time()

    def _check(item: tuple[str, dict]) -> tuple[str, dict, bool]:
        nanoid, entry = item
        ok = check_stream(entry["url"])
        return nanoid, entry, ok

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
        futs = [ex.submit(_check, item) for item in to_check]
        for i, fut in enumerate(as_completed(futs), 1):
            nanoid, entry, ok = fut.result()
            if ok:
                entry["inactive_count"] = 0
                entry["last_ok"] = now
                entry["active"] = True
            else:
                entry["inactive_count"] = entry["inactive_count"] + 1
                entry["active"] = entry["inactive_count"] < MAX_INACTIVE_COUNT
            results.append(entry)
            if i % 25 == 0:
                print(f"  {i}/{len(to_check)}...")

    print(f"Checks em {time.time() - t0:.1f}s")

    # 2) Canais que sumiram do catálogo oficial: contam como inativos
    for nanoid, old in prev.items():
        if nanoid in catalog:
            continue
        entry = {
            "nanoid": nanoid,
            "name": old.get("name", nanoid),
            "url": old.get("url", ""),
            "kind": old.get("kind", "stream"),
            "category": old.get("category", "Geral"),
            "category_slug": old.get("category_slug", "general"),
            "isGeoBlocked": old.get("isGeoBlocked", False),
            "languages": old.get("languages") or [],
            "inactive_count": int(old.get("inactive_count") or 0) + 1,
            "first_seen": old.get("first_seen") or now,
            "last_seen": old.get("last_seen") or now,
            "last_ok": old.get("last_ok"),
            "active": False,
        }
        entry["active"] = entry["inactive_count"] < MAX_INACTIVE_COUNT
        if entry["active"] and entry["url"]:
            results.append(entry)
        # se atingiu o limite, simplesmente não entra na lista (removido)

    # Filtra só ativos para a playlist
    active = [c for c in results if c.get("active")]
    # Ordena por categoria + nome
    active.sort(key=lambda c: (c.get("category") or "", c.get("name") or ""))

    # Atualiza state com todos os resultados (ativos + inativos ainda dentro do limite)
    new_channels: dict[str, dict] = {}
    for c in results:
        if c.get("active") or c.get("inactive_count", 0) < MAX_INACTIVE_COUNT:
            new_channels[c["nanoid"]] = {
                "name": c["name"],
                "url": c["url"],
                "kind": c.get("kind"),
                "category": c.get("category"),
                "category_slug": c.get("category_slug"),
                "isGeoBlocked": c.get("isGeoBlocked"),
                "languages": c.get("languages"),
                "inactive_count": c.get("inactive_count", 0),
                "first_seen": c.get("first_seen"),
                "last_seen": c.get("last_seen"),
                "last_ok": c.get("last_ok"),
            }

    state["channels"] = new_channels
    state["last_update"] = now
    state["update_count"] = int(state.get("update_count") or 0) + 1
    state["stats"] = {
        "catalog": len(catalog),
        "active": len(active),
        "checked": len(to_check),
        "removed_this_run": len([c for c in results if not c.get("active")]),
    }
    return active


# ---------------------------------------------------------------------------
# M3U generation (otimizado SS IPTV)
# ---------------------------------------------------------------------------
def write_m3u(channels: list[dict], path: Path) -> None:
    lines = [
        "#EXTM3U",
        "#EXTINF:-1 tvg-id=\"\" tvg-name=\"Atualizado\" group-title=\"Info\","
        f"Atualizado {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}",
        "https://famelack.com",
    ]
    for ch in channels:
        name = ch["name"].replace(",", " ")
        group = ch.get("category") or "Geral"
        # SS IPTV: group-title + tvg-name
        extinf = (
            f'#EXTINF:-1 tvg-id="{ch["nanoid"]}" '
            f'tvg-name="{name}" '
            f'group-title="{group}",'
            f"{name}"
        )
        lines.append(extinf)
        lines.append(ch["url"])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_channels_json(channels: list[dict], path: Path) -> None:
    slim = [
        {
            "name": c["name"],
            "url": c["url"],
            "category": c.get("category"),
            "nanoid": c["nanoid"],
        }
        for c in channels
    ]
    path.write_text(json.dumps(slim, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main() -> None:
    print("=== Famelack BR → M3U (SS IPTV) ===")
    catalog = build_current_catalog()
    print(f"Catálogo oficial (streams diretos): {len(catalog)}")

    state = load_state()
    active = merge_and_check(catalog, state)
    save_state(state)

    write_m3u(active, PLAYLIST_FILE)
    write_channels_json(active, CHANNELS_JSON)

    stats = state.get("stats") or {}
    print(f"\nPlaylist: {PLAYLIST_FILE} ({len(active)} canais ativos)")
    print(f"State: update #{state.get('update_count')} | "
          f"ativos={stats.get('active')} removidos_nesta_rodada={stats.get('removed_this_run')}")
    print("OK")


if __name__ == "__main__":
    main()
