"""
cache_http.py — Cache disque local (24 h), retries réseau résilients et nettoyage du cache.

Rôle dans le pipeline :
1. Éviter de re-télécharger les mêmes pages avant 24 h (`get_cached_or_fetch`).
2. Relancer automatiquement en cas de ralentissement ou erreur transitoire (`Timeout`, `429`, `5xx`)
   sans jamais contourner un refus d'accès (`401`/`403`).
3. Purger du dossier `cache/` les pages expirées (> 24 h) et les fiches d'offres disparues (`clean_cache`).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import time
from typing import Any, Optional
from urllib.robotparser import RobotFileParser

import requests

from enrichissement import normalize_job_url
from modele import CACHE_DIR, DATA_DIR, DEFAULT_CACHE_TTL_SECONDS, USER_AGENT


def check_robots_permission(
    session: requests.Session,
    base_url: str,
    target_url: str,
    default_delay: float = 2.0,
) -> tuple[bool, float]:
    """
    Vérifie `robots.txt` pour un site (avec mise en cache par session pour éviter les requêtes
    répétées sur `/robots.txt`) et retourne `(autorisé, crawl_delay)`.
    """
    key = base_url.rstrip("/")
    cache_map = getattr(session, "_robots_cache", None)
    if not isinstance(cache_map, dict):
        cache_map = {}
        try:
            setattr(session, "_robots_cache", cache_map)
        except Exception:
            pass

    if key in cache_map:
        rp = cache_map[key]
        if rp is None:
            return True, default_delay
        allowed = rp.can_fetch(USER_AGENT, target_url)
        delay = rp.crawl_delay(USER_AGENT) or rp.crawl_delay("*") or default_delay
        return allowed, float(delay)

    rp = RobotFileParser()
    try:
        resp = session.get(f"{key}/robots.txt", timeout=8)
        if resp.status_code == 200:
            rp.parse(resp.text.splitlines())
            cache_map[key] = rp
            allowed = rp.can_fetch(USER_AGENT, target_url)
            delay = rp.crawl_delay(USER_AGENT) or rp.crawl_delay("*") or default_delay
            return allowed, float(delay)
        cache_map[key] = None
    except requests.RequestException:
        cache_map[key] = None
    return True, default_delay


def _cache_file_for_url(url: str, cache_dir: Path = CACHE_DIR) -> Path:
    """Retourne le chemin du fichier JSON de cache associé à une URL."""
    digest = hashlib.sha256(url.strip().encode("utf-8")).hexdigest()
    return cache_dir / f"{digest}.json"


def from_cache_check(
    url: str,
    cache_dir: Path = CACHE_DIR,
    ttl_seconds: int = DEFAULT_CACHE_TTL_SECONDS,
) -> bool:
    """Vérifie rapidement si une URL est déjà présente et valide dans le cache disque local."""
    cf = _cache_file_for_url(url, cache_dir=cache_dir)
    if not cf.exists():
        return False
    try:
        payload = json.loads(cf.read_text(encoding="utf-8"))
        return (time.time() - float(payload.get("fetched_at", 0.0))) < ttl_seconds
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return False


def get_cached_or_fetch(
    session: requests.Session,
    url: str,
    cache_dir: Path = CACHE_DIR,
    ttl_seconds: int = DEFAULT_CACHE_TTL_SECONDS,
    delay: float = 0.0,
    use_cache: bool = True,
    max_retries: int = 3,
    timeout: int = 20,
) -> tuple[str, bool]:
    """
    Récupère le contenu d'une URL depuis le cache disque (si valide < 24 h) ou via HTTP.
    Effectue jusqu'à `max_retries` tentatives en cas d'erreur transitoire (Timeout, ConnectionError, 429, 5xx)
    sans jamais contourner 401/403. Retourne `(contenu_texte, depuis_cache)`.
    """
    cache_file = _cache_file_for_url(url, cache_dir=cache_dir)
    now = time.time()

    if use_cache and cache_file.exists():
        try:
            payload = json.loads(cache_file.read_text(encoding="utf-8"))
            fetched_at = float(payload.get("fetched_at", 0.0))
            content = payload.get("content")
            if isinstance(content, str) and (now - fetched_at) < ttl_seconds:
                return content, True
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            pass

    if delay > 0:
        time.sleep(delay)

    attempts = max(1, max_retries)
    resp = None
    last_exc: Optional[Exception] = None
    for attempt in range(1, attempts + 1):
        try:
            resp = session.get(url, timeout=timeout)
            status_code = getattr(resp, "status_code", None)
            if isinstance(status_code, int) and status_code in (429, 500, 502, 503, 504) and attempt < attempts:
                retry_after_raw = getattr(resp, "headers", {}).get("Retry-After") if hasattr(resp, "headers") else None
                wait_s = min(10.0, float(retry_after_raw)) if (retry_after_raw and str(retry_after_raw).isdigit()) else (1.5 * attempt)
                time.sleep(wait_s)
                continue
            resp.raise_for_status()
            last_exc = None
            break
        except (requests.Timeout, requests.ConnectionError) as exc:
            last_exc = exc
            if attempt < attempts:
                time.sleep(1.5 * attempt)
                continue
            raise
        except requests.HTTPError as exc:
            last_exc = exc
            status_code = getattr(getattr(exc, "response", None), "status_code", None)
            if isinstance(status_code, int) and status_code in (429, 500, 502, 503, 504) and attempt < attempts:
                time.sleep(1.5 * attempt)
                continue
            raise

    if resp is None:
        raise last_exc or requests.RequestException(f"Échec de téléchargement : {url}")

    text_content = resp.text

    if use_cache:
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            cache_payload = {
                "url": url,
                "fetched_at": time.time(),
                "content": text_content,
            }
            cache_file.write_text(json.dumps(cache_payload, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass

    return text_content, False


def _is_offer_detail_url(url: str) -> bool:
    """Indique si une URL correspond à une fiche d'offre individuelle (et non à une page de recherche)."""
    u = (url or "").lower()
    if any(
        marker in u
        for marker in (
            "/jobsearch/rechercheemplois",
            "_i10lfr",
            "/fr/jobs?",
            "/recherche-emploi?",
            "remotive.com/api/remote-jobs",
        )
    ):
        return False
    return any(
        marker in u
        for marker in ("/offredemploi/", "/offre-emploi/", "/view?id=", "/job/", "/voir-offre/", "/emplois/", "remotive.com/")
    )


def clean_cache(
    cache_dir: Path = CACHE_DIR,
    data_dir: Path = DATA_DIR,
    ttl_seconds: int = DEFAULT_CACHE_TTL_SECONDS,
    now: Optional[float] = None,
) -> dict[str, Any]:
    """
    Supprime de `cache/` les pages expirées (> 24 h) et les pages des offres qui ne sont plus
    en ligne (disparues ou absentes d'offres_unifiees.json). Retourne les statistiques libérées.
    """
    if not cache_dir.is_dir():
        return {"pages_supprimees": 0, "disparues": 0, "expirees": 0, "octets_liberes": 0, "mo_liberes": 0.0}

    current_time = time.time() if now is None else now
    active_urls: set[str] = set()
    active_urls_loaded = False
    unified_path = data_dir / "offres_unifiees.json"
    if unified_path.is_file():
        try:
            unified_items = json.loads(unified_path.read_text(encoding="utf-8"))
            if isinstance(unified_items, list):
                active_urls_loaded = True
                for item in unified_items:
                    if not isinstance(item, dict):
                        continue
                    for key in ("url", "url_partenaire"):
                        val = item.get(key)
                        if isinstance(val, str) and val.strip():
                            active_urls.add(val.strip())
                            active_urls.add(normalize_job_url(val))
        except (OSError, ValueError, json.JSONDecodeError):
            pass

    disparues_urls: set[str] = set()
    report_path = data_dir / "rapport_collecte.json"
    if report_path.is_file():
        try:
            rep = json.loads(report_path.read_text(encoding="utf-8"))
            changements = rep.get("changements_depuis_precedente") or {}
            for disp in changements.get("disparues") or []:
                u = disp.get("url") if isinstance(disp, dict) else None
                if isinstance(u, str) and u.strip():
                    disparues_urls.add(u.strip())
                    disparues_urls.add(normalize_job_url(u))
        except (OSError, ValueError, json.JSONDecodeError):
            pass

    removed_disparues = 0
    removed_expirees = 0
    freed_bytes = 0

    for path in cache_dir.glob("*.json"):
        try:
            file_size = path.stat().st_size
            payload = json.loads(path.read_text(encoding="utf-8"))
            url = str(payload.get("url") or "").strip()
            fetched_at = float(payload.get("fetched_at", 0.0))
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            file_size = path.stat().st_size if path.exists() else 0
            path.unlink(missing_ok=True)
            removed_expirees += 1
            freed_bytes += file_size
            continue

        norm_url = normalize_job_url(url) if url else ""
        is_expired = (current_time - fetched_at) >= ttl_seconds
        is_disappeared = bool(url) and (
            url in disparues_urls
            or norm_url in disparues_urls
            or (active_urls_loaded and _is_offer_detail_url(url) and url not in active_urls and norm_url not in active_urls)
        )

        if is_expired or is_disappeared:
            path.unlink(missing_ok=True)
            freed_bytes += file_size
            if is_expired:
                removed_expirees += 1
            else:
                removed_disparues += 1

    total_removed = removed_disparues + removed_expirees
    return {
        "pages_supprimees": total_removed,
        "disparues": removed_disparues,
        "expirees": removed_expirees,
        "octets_liberes": freed_bytes,
        "mo_liberes": round(freed_bytes / (1024 * 1024), 2),
    }
