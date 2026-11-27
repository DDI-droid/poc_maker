"""Tests never touch real services or the machine's real configuration.

config.py loads the repo's .env into the process environment, and on a deployment box that .env turns on login,
the DPA Bitbucket connector and publishing, with real tokens. On box1 that made the suite create 9 real repos in
DPA's Bitbucket (tests that drive a project to "live" published it) and fail 13 tests that expect login off. Every
test now starts from neutral settings and no credentials; a test that needs a feature turns it on itself.
"""

import os

import pytest

from pocmaker import config

NEUTRAL = {
    "POCMAKER_AUTH_REQUIRED": "false",
    "POCMAKER_BITBUCKET_PUSH": "false",
    "POCMAKER_BITBUCKET_PROJECT_PER_POC": "false",
    "POCMAKER_BITBUCKET_WORKSPACE": "",
    "POCMAKER_BITBUCKET_PUSH_WORKSPACE": "",
    "POCMAKER_BITBUCKET_PROJECT": "",
    "POCMAKER_TRANSCRIBE_LANGUAGE": "",  # auto-detect
}
SECRETS = ("BITBUCKET_API_TOKEN", "BITBUCKET_ACCESS_TOKEN", "BITBUCKET_EMAIL", "OPENAI_API_KEY", "SUTRADHAR_API_KEY",
           "MIMO_API_KEY", "GITHUB_TOKEN", "GH_TOKEN")


_get_settings = config.get_settings  # the real, cached function (some tests swap config.get_settings out)


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch):
    for k, v in NEUTRAL.items():
        monkeypatch.setenv(k, v)
    for k in SECRETS:
        monkeypatch.delenv(k, raising=False)
    # Anything else the deployment .env set (sign-up closed, a models file, ports...) is dropped too, and the .env
    # file is not re-read when a test builds Settings.
    for k in [k for k in os.environ if k.startswith("POCMAKER_") and k not in NEUTRAL]:
        monkeypatch.delenv(k)
    monkeypatch.setitem(config.Settings.model_config, "env_file", None)
    _get_settings.cache_clear()
    yield
    _get_settings.cache_clear()
