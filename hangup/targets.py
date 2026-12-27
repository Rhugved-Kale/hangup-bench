"""The paths a request can take to the model: direct, a plain relay, and each gateway.

Every gateway runs its newest stable image with default settings. The configuration below is the
minimum that makes it forward chat requests to the fake model. Images are pinned by digest.
"""

import json
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace

import aiohttp

UPSTREAM = "http://host.docker.internal:18180"  # the fake model, seen from inside Docker
# Fresh on every start, for throwaway containers that only listen on 127.0.0.1.
LOCAL_KEY = "sk-" + secrets.token_hex(32)
PASSWORD = secrets.token_hex(9)


@dataclass(frozen=True)
class Target:
    name: str
    label: str
    kind: str  # "direct", "relay", "gateway" or "fix"
    version: str = ""
    image: str = ""
    port: int = 0
    docs: str = ""
    path: str = "/v1"
    model: str = "fake"
    api_key: str = "sk-local"
    headers: dict[str, str] = field(default_factory=dict)
    files: dict[str, str] = field(default_factory=dict)  # path in container -> text
    env: dict[str, str] = field(default_factory=dict)
    args: tuple[str, ...] = ()
    extra_ports: tuple[int, ...] = ()
    # Called with {container port: base URL} once the container is up; returns the API key to use.
    setup: Callable[[dict[int, str]], Awaitable[str]] | None = None
    setting: str = ""  # for kind "fix": the documented setting that was changed


async def _new_api_setup(urls: dict[int, str]) -> str:
    base = urls[3000]
    async with aiohttp.ClientSession() as http:

        async def call(method: str, path: str, body: dict | None = None):
            async with http.request(method, base + path, json=body) as r:
                reply = await r.json()
            if not reply.get("success"):
                raise RuntimeError(f"{path}: {reply.get('message')}")
            return reply.get("data")

        user = {"username": "root", "password": PASSWORD}
        new = {**user, "confirmPassword": PASSWORD, "SelfUseModeEnabled": True}
        await call("POST", "/api/setup", new)
        login = await call("POST", "/api/user/login", user)
        http.headers.update(
            {"Authorization": f"Bearer {login['access_token']}", "New-Api-User": "1"}
        )
        channel = {
            "type": 1,
            "name": "fake",
            "key": "sk-local",
            "base_url": UPSTREAM,
            "models": "fake",
            "group": "default",
            "status": 1,
        }
        await call("POST", "/api/channel/", {"mode": "single", "channel": channel})
        token = {"name": "hangup", "unlimited_quota": True, "expired_time": -1, "group": "default"}
        await call("POST", "/api/token/", token)
        listed = await call("GET", "/api/token/?p=1&size=5")
        key = await call("POST", f"/api/token/{listed['items'][0]['id']}/key")
        return "sk-" + key["key"].removeprefix("sk-")


async def _higress_setup(urls: dict[int, str]) -> str:
    base = urls[8001]
    jar = aiohttp.CookieJar(unsafe=True)  # the console is on a bare IP address
    async with aiohttp.ClientSession(cookie_jar=jar, raise_for_status=True) as http:

        async def post(path: str, body: dict) -> None:
            async with http.post(base + path, json=body):
                pass

        admin = {"name": "admin", "displayName": "admin", "password": PASSWORD}
        await post("/system/init", {"adminUser": admin, "configs": {}})
        await post("/session/login", {"username": "admin", "password": PASSWORD})
        provider = {
            "name": "fake",
            "type": "openai",
            "protocol": "openai/v1",
            "tokens": ["sk-local"],
            "rawConfigs": {"openaiCustomUrl": f"{UPSTREAM}/v1"},
        }
        await post("/v1/ai/providers", provider)
        route = {
            "name": "fake",
            "domains": [],
            "pathPredicate": {"matchType": "PRE", "matchValue": "/"},
            "upstreams": [{"provider": "fake", "weight": 100}],
        }
        await post("/v1/ai/routes", route)
    return "sk-local"


_LITELLM = f"""\
model_list:
  - model_name: fake
    litellm_params:
      model: openai/fake
      api_base: {UPSTREAM}/v1
      api_key: sk-local
"""

_KONG = f"""\
_format_version: "3.0"
services:
  - name: chat
    url: http://localhost:32000
    routes:
      - name: chat
        paths: ["/v1/chat/completions"]
        plugins:
          - name: ai-proxy
            config:
              route_type: llm/v1/chat
              auth: {{header_name: Authorization, header_value: Bearer sk-local}}
              model:
                provider: openai
                name: fake
                options: {{upstream_url: "{UPSTREAM}/v1/chat/completions"}}
"""

_APISIX = f"""\
routes:
  - uri: /v1/chat/completions
    methods: [POST]
    plugins:
      ai-proxy:
        provider: openai-compatible
        auth: {{header: {{Authorization: Bearer sk-local}}}}
        override: {{endpoint: "{UPSTREAM}/v1/chat/completions"}}
#END
"""
_APISIX_CONF = """\
deployment:
  role: data_plane
  role_data_plane: {config_provider: yaml}
"""

_BIFROST = {
    # Inference needs a virtual key by default. Turned off: it only decides who may call.
    "client": {"enforce_auth_on_inference": False},
    "providers": {
        "openai": {
            "keys": [{"name": "k", "value": "sk-local", "models": ["*"], "weight": 1}],
            "network_config": {"base_url": UPSTREAM, "allow_private_network": True},
        }
    },
}

_AGENTGATEWAY = f"""\
llm:
  port: 4000
  models:
    - name: "*"
      provider: openAI
      params: {{apiKey: sk-local, baseUrl: "{UPSTREAM}/v1"}}
"""

DIRECT = Target("direct", "No gateway", "direct")
RELAY = Target(
    "relay",
    "Plain TCP relay (control)",
    "relay",
    version="socat 1.8.0.3",
    image="alpine/socat:1.8.0.3@sha256:beb4a68d9e4fe6b0f21ea774a0fde6c31f580dde6368939ed70100c5385b015e",
    port=8080,
    args=("TCP-LISTEN:8080,fork,reuseaddr", "TCP:host.docker.internal:18180"),
)

GATEWAYS = [
    Target(
        "litellm",
        "LiteLLM",
        "gateway",
        version="1.115.1",
        image="ghcr.io/berriai/litellm:v1.115.1@sha256:77a5829661ef3bcf03ba661ce9e59668ceaab6e1d1dc6dc52b14811209c43110",
        port=4000,
        docs="https://docs.litellm.ai/docs/proxy/deploy",
        api_key=LOCAL_KEY,
        env={"LITELLM_MASTER_KEY": LOCAL_KEY},  # required to start
        files={"/app/config.yaml": _LITELLM},
        args=("--config", "/app/config.yaml", "--port", "4000"),
    ),
    Target(
        "new-api",
        "New API",
        "gateway",
        version="1.0.0-rc.53",
        image="calciumion/new-api:v1.0.0-rc.53@sha256:23e75ce025da34f2cbb9e5f232fb5ee8db511e01d9ccc600771cf9e2e53cec3f",
        port=3000,
        docs="https://github.com/QuantumNous/new-api",
        setup=_new_api_setup,
    ),
    Target(
        "kong",
        "Kong (ai-proxy)",
        "gateway",
        version="3.9.5",
        image="kong:3.9.5@sha256:f39e2df1b00f104c8c430f423e6753b669a901da7bb420803524dafdf6594683",
        port=8000,
        docs="https://developer.konghq.com/plugins/ai-proxy/",
        files={"/kong/kong.yml": _KONG},
        env={"KONG_DATABASE": "off", "KONG_DECLARATIVE_CONFIG": "/kong/kong.yml"},
    ),
    Target(
        "apisix",
        "APISIX (ai-proxy)",
        "gateway",
        version="3.21.0",
        image="apache/apisix:3.21.0-debian@sha256:1741a8e1186e5c39ea10e6b4fb3e682534d1705efb8328195de5b41ad0657380",
        port=9080,
        docs="https://apisix.apache.org/docs/apisix/plugins/ai-proxy/",
        files={
            "/usr/local/apisix/conf/config.yaml": _APISIX_CONF,
            "/usr/local/apisix/conf/apisix.yaml": _APISIX,
        },
    ),
    Target(
        "portkey",
        "Portkey",
        "gateway",
        version="1.15.2",
        image="portkeyai/gateway:1.15.2@sha256:97f094d9c8a764cbfaa2a7138c0017b247ca923bb06db1b4c13b7f8a33b5200d",
        port=8787,
        docs="https://github.com/Portkey-AI/gateway",
        headers={"x-portkey-provider": "openai", "x-portkey-custom-host": f"{UPSTREAM}/v1"},
    ),
    Target(
        "bifrost",
        "Bifrost",
        "gateway",
        version="2.9.2",
        image="maximhq/bifrost:v2.9.2@sha256:1d0a243bf1d1c3e52c4673e0b8a0fca937774c3172e46023d1b5865cde76352e",
        port=8080,
        docs="https://docs.getbifrost.ai",
        files={"/app/data/config.json": json.dumps(_BIFROST, indent=2)},
        model="openai/fake",
    ),
    Target(
        "higress",
        "Higress",
        "gateway",
        version="2.2.8",
        image="higress-registry.cn-hangzhou.cr.aliyuncs.com/higress/all-in-one:2.2.8@sha256:dee41e6f63958b6754565a80aa0e98ef2544bf14eff0491249a936315229bd4f",
        port=8080,
        extra_ports=(8001,),
        docs="https://higress.ai/en/docs/latest/overview/what-is-higress/",
        setup=_higress_setup,
    ),
    Target(
        "agentgateway",
        "agentgateway",
        "gateway",
        version="1.8.1",
        image="ghcr.io/agentgateway/agentgateway:v1.8.1@sha256:d6298255637ec9712b02287d7eb097dc419dd2093b0946567714b51838b9b695",
        port=4000,
        docs="https://agentgateway.dev/docs/",
        files={"/config.yaml": _AGENTGATEWAY},
        args=("-f", "/config.yaml"),
    ),
]

_BY_NAME = {t.name: t for t in GATEWAYS}
FIXES = [
    replace(
        _BY_NAME["litellm"],
        name="litellm+fix",
        label="LiteLLM with cancel_on_disconnect",
        kind="fix",
        files={"/app/config.yaml": _LITELLM + "general_settings:\n  cancel_on_disconnect: true\n"},
        setting="general_settings.cancel_on_disconnect: true",
    ),
    replace(
        _BY_NAME["kong"],
        name="kong+fix",
        label="Kong with lua_check_client_abort",
        kind="fix",
        env={**_BY_NAME["kong"].env, "KONG_NGINX_PROXY_LUA_CHECK_CLIENT_ABORT": "on"},
        setting="KONG_NGINX_PROXY_LUA_CHECK_CLIENT_ABORT=on",
    ),
    replace(
        _BY_NAME["apisix"],
        name="apisix+fix",
        label="APISIX with lua_check_client_abort",
        kind="fix",
        files={
            **_BY_NAME["apisix"].files,
            "/usr/local/apisix/conf/config.yaml": _APISIX_CONF
            + "nginx_config:\n"
            + "  http_server_configuration_snippet: lua_check_client_abort on;\n",
        },
        setting="nginx_config.http_server_configuration_snippet: lua_check_client_abort on;",
    ),
]

ALL = {t.name: t for t in [DIRECT, RELAY, *GATEWAYS, *FIXES]}
