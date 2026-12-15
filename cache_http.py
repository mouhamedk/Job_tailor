"""
cache_http.py — Cache disque local (24 h), retries réseau résilients et nettoyage du cache.

Rôle dans le pipeline :
1. Éviter de re-télécharger les mêmes pages avant 24 h (`get_cached_or_fetch`).
2. Interrompre immédiatement sans nouvelle tentative en cas de `401`, `403` ou `429` (`AccessBlockedError`)
   et relancer uniquement les erreurs transitoires (`Timeout`, `ConnectionError`, `5xx`).
3. Purger du dossier `cache/` les pages expirées (> 24 h), explicitement disparues ou corrompues (`clean_cache`).
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import threading
import time
from typing import Any, Optional
from urllib.robotparser import RobotFileParser

import requests

from enrichissement import normalize_job_url
from modele import CACHE_DIR, DATA_DIR, DEFAULT_CACHE_TTL_SECONDS, USER_AGENT

_CACHE_WRITE_LOCK = threading.RLock()


class AccessBlockedError(requests.HTTPError):
    """Levée dès qu'un site répond HTTP 401, 403 ou 429 (arrêt immédiat sans retry)."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        url: str,
        retry_after: Optional[str] = None,
        response: Optional[requests.Response] = None,
    ) -> None:
        super().__init__(message, response=response)
        self.status_code = status_code
        self.url = url
        self.retry_after = retry_after


def check_robots_permission(
    session: requests.Session,
    base_url: str,
    target_url: str,
    default_delay: float = 2.0,
) -> tuple[bool, float]:
    """
    Vérifie `robots.txt` pour un site (avec mise en cache par session pour éviter les requêtes
    répétées sur `/robots.txt`) et retourne `(autorisé, crawl_delay)`.
    Comportement strict (fail-closed) : en cas d'erreur réseau, `403`, `429` ou `5xx`, retourne `(False, default_delay)`.
    Seule une réponse `404` (absence confirmée de `robots.txt`) autorise par défaut.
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
        if rp is True:
            return True, float(default_delay)
        if rp is False or rp is None:
            return False, float(default_delay)
        allowed = rp.can_fetch(USER_AGENT, target_url)
        delay = rp.crawl_delay(USER_AGENT) or rp.crawl_delay("*") or default_delay
        return allowed, float(delay)

    rp = RobotFileParser()
    try:
        resp = session.get(f"{key}/robots.txt", timeout=8)
        status_code = getattr(resp, "status_code", 0)
        if status_code == 200:
            rp.parse(resp.text.splitlines())
            cache_map[key] = rp
            allowed = rp.can_fetch(USER_AGENT, target_url)
            delay = rp.crawl_delay(USER_AGENT) or rp.crawl_delay("*") or default_delay
            return allowed, float(delay)
        if status_code == 404:
            cache_map[key] = True
            return True, float(default_delay)
        cache_map[key] = False
        return False, float(default_delay)
    except requests.RequestException:
        cache_map[key] = False
        return False, float(default_delay)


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
    Effectue jusqu'à `max_retries` tentatives uniquement sur erreur transitoire (`Timeout`, `ConnectionError`, `5xx`)
    et s'arrête immédiatement (`AccessBlockedError`, zéro retry) sur `401`, `403` ou `429`.
    Retourne `(contenu_texte, depuis_cache)`.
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
            if isinstance(status_code, int) and status_code in (401, 403, 429):
                retry_after_raw = getattr(resp, "headers", {}).get("Retry-After") if hasattr(resp, "headers") else None
                raise AccessBlockedError(
                    f"Accès refusé ou limité (HTTP {status_code}) sur {url}",
                    status_code=status_code,
                    url=url,
                    retry_after=str(retry_after_raw) if retry_after_raw is not None else None,
                    response=resp,
                )
            if isinstance(status_code, int) and status_code in (500, 502, 503, 504) and attempt < attempts:
                time.sleep(1.5 * attempt)
                continue
            resp.raise_for_status()
            last_exc = None
            break
        except AccessBlockedError:
            raise
        except (requests.Timeout, requests.ConnectionError) as exc:
            last_exc = exc
            if attempt < attempts:
                time.sleep(1.5 * attempt)
                continue
            raise
        except requests.HTTPError as exc:
            last_exc = exc
            status_code = getattr(getattr(exc, "response", None), "status_code", None)
            if isinstance(status_code, int) and status_code in (401, 403, 429):
                raise AccessBlockedError(
                    f"Accès refusé ou limité (HTTP {status_code}) sur {url}",
                    status_code=status_code,
                    url=url,
                    response=getattr(exc, "response", None),
                ) from exc
            if isinstance(status_code, int) and status_code in (500, 502, 503, 504) and attempt < attempts:
                time.sleep(1.5 * attempt)
                continue
            raise

    if resp is None:
        raise last_exc or requests.RequestException(f"Échec de téléchargement : {url}")

    text_content = resp.text

    if use_cache:
        tmp_path: Optional[Path] = None
        try:
            with _CACHE_WRITE_LOCK:
                cache_dir.mkdir(parents=True, exist_ok=True)
                cache_payload = {
                    "url": url,
                    "fetched_at": time.time(),
                    "content": text_content,
                }
                tmp_path = cache_file.with_name(f".{cache_file.name}.{os.getpid()}.{threading.get_ident()}.tmp")
                tmp_path.write_text(json.dumps(cache_payload, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp_path, cache_file)
        except OSError:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink(missing_ok=True)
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
    Supprime de `cache/` uniquement :
    - les pages expirées (`>= ttl_seconds`),
    - les pages dont l'URL figure explicitement dans `changements_depuis_precedente.disparues`,
    - les fichiers JSON corrompus/illisibles (comptés séparément dans `corrompues`).
    Conserve les pages encore valides (y compris offres rejetées hors-TI/pré-2026) pour économiser le réseau.
    """
    if not cache_dir.is_dir():
        return {"pages_supprimees": 0, "disparues": 0, "expirees": 0, "corrompues": 0, "octets_liberes": 0, "mo_liberes": 0.0}

    current_time = time.time() if now is None else now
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
    removed_corrompues = 0
    freed_bytes = 0

    for path in cache_dir.glob("*.json"):
        try:
            file_size = path.stat().st_size
            payload = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict) or not isinstance(payload.get("content"), str):
                raise ValueError("Entrée de cache invalide")
            url = str(payload.get("url") or "").strip()
            fetched_at = float(payload["fetched_at"])
        except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
            file_size = path.stat().st_size if path.exists() else 0
            path.unlink(missing_ok=True)
            removed_corrompues += 1
            freed_bytes += file_size
            continue

        norm_url = normalize_job_url(url) if url else ""
        is_expired = (current_time - fetched_at) >= ttl_seconds
        is_disappeared = bool(url) and (url in disparues_urls or norm_url in disparues_urls)

        if is_expired or is_disappeared:
            path.unlink(missing_ok=True)
            freed_bytes += file_size
            if is_expired:
                removed_expirees += 1
            else:
                removed_disparues += 1

    total_removed = removed_disparues + removed_expirees + removed_corrompues
    return {
        "pages_supprimees": total_removed,
        "disparues": removed_disparues,
        "expirees": removed_expirees,
        "corrompues": removed_corrompues,
        "octets_liberes": freed_bytes,
        "mo_liberes": round(freed_bytes / (1024 * 1024), 2),
    }
