"""Isolation for processes that run generated code: agent shell commands, build checks and POC servers.

POC Maker's own provider keys (OPENAI_API_KEY, SUTRADHAR_API_KEY, ... loaded from its .env into os.environ) must
never reach code an agent wrote or a command an agent chose. `clean_env` builds a child environment from an
allowlist of harmless variables (paths, locale, proxies, CA bundles, tool caches) and drops anything that looks like
a credential, plus every variable models.yaml names as a provider key.
"""

from __future__ import annotations

import logging
import os
import re

log = logging.getLogger(__name__)

SAFE_VARS = {
    # POSIX basics and locale
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LANGUAGE", "TERM", "TZ", "TMPDIR", "PWD",
    # Network: proxies and CA bundles are needed to install packages and call APIs; they are not secrets
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "no_proxy", "all_proxy",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "NODE_EXTRA_CA_CERTS", "PIP_CERT",
    # Toolchains
    "NVM_DIR", "NVM_BIN", "NVM_INC", "UV_CACHE_DIR", "UV_PYTHON_INSTALL_DIR", "UV_INDEX_URL", "PIP_INDEX_URL",
    "PIP_EXTRA_INDEX_URL", "PIP_CACHE_DIR", "npm_config_cache", "NPM_CONFIG_CACHE", "PLAYWRIGHT_BROWSERS_PATH",
    # Windows: without SYSTEMROOT, Python sockets and many tools fail
    "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "USERPROFILE", "APPDATA",
    "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "HOMEDRIVE", "HOMEPATH", "USERNAME",
    "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS",
}
SAFE_PREFIXES = ("LC_", "XDG_")
# Names that look like credentials are dropped even when allowlisted (e.g. UV_INDEX_..._PASSWORD).
SECRETISH = re.compile(r"KEY|TOKEN|SECRET|PASSW|CREDENTIAL|AUTH|COOKIE|SESSION|PRIVATE", re.I)


def provider_key_vars() -> set[str]:
    """Env var names models.yaml uses for POC Maker's own provider keys."""
    try:
        from .config import get_models

        return {p.api_key_env for p in get_models().providers.values() if p.api_key_env}
    except Exception:  # a broken models.yaml must not open the door: the pattern filter still applies
        log.warning("could not read provider key names from models.yaml", exc_info=True)
        return set()


def clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """A child-process environment without POC Maker's keys or anything credential-like.

    `extra` is applied last and is trusted (e.g. the keys the user supplied for this POC, or CI=1)."""
    drop = provider_key_vars()
    env = {
        k: v for k, v in os.environ.items()
        if (k in SAFE_VARS or k.upper() in SAFE_VARS or k.startswith(SAFE_PREFIXES))
        and not SECRETISH.search(k) and k not in drop
    }
    env.update(extra or {})
    return env
