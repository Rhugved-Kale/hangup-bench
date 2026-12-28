"""The paths a request can take to the model: direct, a plain relay, and each gateway.

Every gateway runs the newest release that its project publishes as an image, with default
settings. The configuration below is the minimum that makes it forward chat requests to the fake
model. Images are pinned.
"""

import json
import secrets
import uuid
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
    docker_args: tuple[str, ...] = ()
    extra_ports: tuple[int, ...] = ()
    # Called with {container port: base URL} once the container is up; returns the API key to use.
    setup: Callable[[dict[int, str]], Awaitable[str]] | None = None
    concurrency: int = 10  # hang-ups in flight at once
    base: str = ""  # for kind "fix": the path without the setting
    setting: str = ""  # for kind "fix": the documented setting that was changed


class _Admin:
    """Small JSON client for a gateway's admin API. Keeps cookies and fails on any HTTP error."""

    def __init__(self, base: str):
        self.base = base

    async def __aenter__(self):
        jar = aiohttp.CookieJar(unsafe=True)  # the server is on a bare IP address
        self.http = aiohttp.ClientSession(cookie_jar=jar, raise_for_status=True)
        return self

    async def __aexit__(self, *_exc):
        await self.http.close()

    def bearer(self, token: str) -> None:
        self.http.headers["Authorization"] = f"Bearer {token}"

    async def __call__(self, path: str, body: dict | None = None) -> dict:
        """POST the body, or GET if there is none."""
        self.http.headers["Idempotency-Key"] = str(uuid.uuid4())  # gpt-load requires one
        method = "GET" if body is None else "POST"
        async with self.http.request(method, self.base + path, json=body) as r:
            return json.loads(await r.text() or "null")


async def _new_api_setup(urls: dict[int, str]) -> str:
    async with _Admin(urls[3000]) as call:

        async def ok(path: str, body: dict | None = None):
            reply = await call(path, body)  # errors come back as HTTP 200
            if not reply["success"]:
                raise RuntimeError(f"{path}: {reply['message']}")
            return reply.get("data")

        user = {"username": "root", "password": PASSWORD}
        new = {**user, "confirmPassword": PASSWORD, "SelfUseModeEnabled": True}
        await ok("/api/setup", new)
        call.bearer((await ok("/api/user/login", user))["access_token"])
        call.http.headers["New-Api-User"] = "1"
        channel = {
            "type": 1,
            "name": "fake",
            "key": "sk-local",
            "base_url": UPSTREAM,
            "models": "fake",
            "group": "default",
            "status": 1,
        }
        await ok("/api/channel/", {"mode": "single", "channel": channel})
        token = {"name": "hangup", "unlimited_quota": True, "expired_time": -1, "group": "default"}
        await ok("/api/token/", token)
        listed = await ok("/api/token/?p=1&size=5")
        key = await ok(f"/api/token/{listed['items'][0]['id']}/key", {})
        return "sk-" + key["key"].removeprefix("sk-")


async def _node_router_setup(urls: dict[int, str]) -> str:
    """9router and OmniRoute share this admin API."""
    async with _Admin(urls[20128]) as call:
        await call("/api/auth/login", {"password": PASSWORD})
        node = {
            "name": "fake",
            "prefix": "fake",
            "apiType": "chat",
            "type": "openai-compatible",
            "baseUrl": f"{UPSTREAM}/v1",
        }
        made = await call("/api/provider-nodes", node)
        link = {"provider": made["node"]["id"], "apiKey": "sk-local", "name": "fake"}
        await call("/api/providers", link)
        return (await call("/api/keys", {"name": "hangup"}))["key"]


async def _freellmapi_setup(urls: dict[int, str]) -> str:
    async with _Admin(urls[3001]) as call:
        user = {"email": "admin@example.com", "password": PASSWORD}
        call.bearer((await call("/api/auth/setup", user))["token"])
        custom = {"baseUrl": f"{UPSTREAM}/v1", "model": "fake", "apiKey": "sk-local"}
        await call("/api/keys/custom", custom)
        return (await call("/api/settings/api-key"))["apiKey"]


async def _gpt_load_setup(urls: dict[int, str]) -> str:
    async with _Admin(urls[3001]) as call:
        call.bearer(LOCAL_KEY)
        group = {
            "name": "fake",
            "channel_id": "openai_compatible",
            "connection_type": "api_key",
            "params": {"base_url": f"{UPSTREAM}/v1"},
            "models": [{"id": "fake", "alias": "", "alias_enabled": False}],
            "credentials": "sk-local",
            "confirm_same_target": False,
        }
        await call("/api/groups", group)
        return (await call("/api/access-keys", {"name": "hangup"}))["data"]["key"]


async def _axonhub_setup(urls: dict[int, str]) -> str:
    async with _Admin(urls[8090]) as call:
        email = "admin@example.com"
        owner = {
            "ownerEmail": email,
            "ownerPassword": PASSWORD,
            "ownerFirstName": "a",
            "ownerLastName": "b",
            "brandName": "hangup",
        }
        await call("/admin/system/initialize", owner)
        login = await call("/admin/auth/signin", {"email": email, "password": PASSWORD})
        call.bearer(login["token"])

        async def gql(query: str, **variables) -> dict:
            reply = await call("/admin/graphql", {"query": query, "variables": variables})
            if reply.get("errors"):
                raise RuntimeError(f"graphql: {reply['errors']}")
            return reply["data"]

        channel = {
            "type": "openai",
            "baseURL": f"{UPSTREAM}/v1",
            "name": "fake",
            "credentials": {"apiKeys": ["sk-local"]},
            "supportedModels": ["fake"],
            "defaultTestModel": "fake",
        }
        create = "mutation($i:CreateChannelInput!){createChannel(input:$i){id}}"
        made = await gql(create, i=channel)
        enable = "mutation($id:ID!){updateChannelStatus(id:$id,status:enabled){status}}"
        await gql(enable, id=made["createChannel"]["id"])
        projects = await gql("{projects(first:1){edges{node{id}}}}")
        project = projects["projects"]["edges"][0]["node"]["id"]
        key = "mutation($i:CreateAPIKeyInput!){createAPIKey(input:$i){key}}"
        made = await gql(key, i={"name": "hangup", "projectID": project})
        return made["createAPIKey"]["key"]


async def _higress_setup(urls: dict[int, str]) -> str:
    async with _Admin(urls[8001]) as call:
        admin = {"name": "admin", "displayName": "admin", "password": PASSWORD}
        await call("/system/init", {"adminUser": admin, "configs": {}})
        await call("/session/login", {"username": "admin", "password": PASSWORD})
        provider = {
            "name": "fake",
            "type": "openai",
            "protocol": "openai/v1",
            "tokens": ["sk-local"],
            "rawConfigs": {"openaiCustomUrl": f"{UPSTREAM}/v1"},
        }
        await call("/v1/ai/providers", provider)
        route = {
            "name": "fake",
            "domains": [],
            "pathPredicate": {"matchType": "PRE", "matchValue": "/"},
            "upstreams": [{"provider": "fake", "weight": 100}],
        }
        await call("/v1/ai/routes", route)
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

_CLIPROXYAPI = f"""\
port: 8317
api-keys: ["{LOCAL_KEY}"]
openai-compatibility:
  - name: fake
    base-url: {UPSTREAM}/v1
    api-key-entries: [{{api-key: sk-local}}]
    models: [{{name: fake, alias: fake}}]
"""

_PLANO = f"""\
version: v0.3.0
listeners:
  - {{name: llm, type: model, port: 12000}}
model_providers:
  - {{model: openai/fake, base_url: "{UPSTREAM}", access_key: sk-local, default: true}}
"""

_MAGPIE_PROVIDER = {
    "id": "fake",
    "name": "Fake",
    "key": "sk-local",
    "chat": f"{UPSTREAM}/v1",
    "models": ["fake"],
}
_CCR = {
    "APIKEY": LOCAL_KEY,
    "Providers": [
        {
            "name": "fake",
            "api_base_url": f"{UPSTREAM}/v1/chat/completions",
            "api_key": "sk-local",
            "models": ["fake"],
        }
    ],
    "Router": {"default": "fake,fake"},
}
_AICLIENT = {
    "REQUIRED_API_KEY": LOCAL_KEY,
    "SERVER_PORT": 3000,
    "HOST": "0.0.0.0",
    "MODEL_PROVIDER": "openai-custom",
    "OPENAI_API_KEY": "sk-local",
    "OPENAI_BASE_URL": f"{UPSTREAM}/v1",
}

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
    Target(
        "omniroute",
        "OmniRoute",
        "gateway",
        version="3.8.56",
        image="cheaperinference/omniroute:3.8.56@sha256:8ec985a2da33731839d8c19810cc19736aee9907ef3869800e167918c090aded",
        port=20128,
        docs="https://github.com/cheaper-inference/OmniRoute",
        env={"INITIAL_PASSWORD": PASSWORD},
        setup=_node_router_setup,
        model="fake/fake",
        concurrency=1,  # it queues requests, so callers would leave before the model was called
    ),
    Target(
        "freellmapi",
        "FreeLLMAPI",
        "gateway",
        version="0.16.88",
        image="ghcr.io/tashfeenahmed/freellmapi:v0.16.88@sha256:3a5c67d3bc8f1857b3995ed7de79d49ce6302c29e9394f82db5e96e84939f805",
        port=3001,
        docs="https://github.com/tashfeenahmed/freellmapi",
        env={
            "ENCRYPTION_KEY": secrets.token_hex(32),
            "FREELLMAPI_HOST_BIND": "127.0.0.1",
            "PROXY_RATE_LIMIT_RPM": "100000",  # the default of 120 refuses this test's load
        },
        setup=_freellmapi_setup,
    ),
    Target(
        "cliproxyapi",
        "CLIProxyAPI",
        "gateway",
        version="8.1.39",
        image="eceasy/cli-proxy-api:v8.1.39@sha256:bef084e426506b68c83b295e4973d368768173a20d14b8a7b8e2339d1cc6d93a",
        port=8317,
        docs="https://github.com/router-for-me/CLIProxyAPI",
        files={"/CLIProxyAPI/config.yaml": _CLIPROXYAPI},
        api_key=LOCAL_KEY,
    ),
    Target(
        "9router",
        "9router",
        "gateway",
        version="0.6.5",
        image="decolua/9router:0.6.5@sha256:3bca9fc1dfde6986ec6b018b079c66a49848d2b372d68501c6a9793ee3790bb5",
        port=20128,
        docs="https://github.com/decolua/9router",
        env={"INITIAL_PASSWORD": PASSWORD},
        setup=_node_router_setup,
        model="fake/fake",
    ),
    Target(
        "magpie",
        "magpie",
        "gateway",
        version="0.1.7899",
        image="ghcr.io/yetone/magpie:0.1.7899@sha256:348678d1241252f8e5aceb435c78fb75faf15a430f518c56c4ecca971866ecb0",
        port=3425,
        docs="https://github.com/yetone/magpie",
        env={"DO_NOT_TRACK": "1"},
        files={
            "/config/magpie/providers.json": json.dumps({"providers": [_MAGPIE_PROVIDER]}),
            "/config/magpie/caller-keys.json": json.dumps(
                [{"id": "hangup", "name": "hangup", "secret": LOCAL_KEY}]
            ),
        },
        docker_args=("--user", "0"),  # it must write next to the mounted files
        api_key=LOCAL_KEY,
    ),
    Target(
        "claude-code-router",
        "Claude Code Router",
        "gateway",
        version="3.1.6",
        image="musistudio/claude-code-router:3.1.6@sha256:ad2a28ae7f7bd4533f24152b95c3afaea3c2a134598edad52a9df786a7e9b67c",
        port=8080,
        docs="https://github.com/musistudio/claude-code-router",
        files={"/data/.claude-code-router/config.json": json.dumps(_CCR)},
        api_key=LOCAL_KEY,
    ),
    Target(
        "aiclient2api",
        "AIClient2API",
        "gateway",
        version="3.8.3",
        image="justlikemaki/aiclient-2-api:3.8.3@sha256:12d7c4e73c70c4dae90107fbe6c661d0f372edebe00bcd43b6b37b47a51ca2cb",
        port=3000,
        docs="https://github.com/justlovemaki/AIClient2API",
        files={"/app/configs/config.json": json.dumps(_AICLIENT)},
        api_key=LOCAL_KEY,
    ),
    Target(
        "gpt-load",
        "GPT-Load",
        "gateway",
        version="2.0.0-rc.72",
        image="ghcr.io/tbphp/gpt-load:2.0.0-rc.72@sha256:0816b7998e31e0da72098cb6aa7ca6c1cf15339f5a7bad8c740c3cc4bd302f72",
        port=3001,
        docs="https://github.com/tbphp/gpt-load",
        env={"AUTH_KEY": LOCAL_KEY},
        setup=_gpt_load_setup,
    ),
    Target(
        "plano",
        "Plano",
        "gateway",
        version="0.4.40",
        image="katanemo/plano:0.4.40@sha256:789a769902402664c3a851827b9c58d018a54dfc6ff476103b302e5adaaf5bc9",
        port=12000,
        docs="https://docs.planoai.dev",
        files={"/app/plano_config.yaml": _PLANO},
        model="openai/fake",
    ),
    Target(
        "axonhub",
        "AxonHub",
        "gateway",
        version="1.0.0-rc.6",
        image="looplj/axonhub:v1.0.0-rc.6@sha256:07820cfb3e1dcdc48d4018d18049c64a50985d9d10548cfd3a735e27f13ed996",
        port=8090,
        docs="https://github.com/looplj/axonhub",
        setup=_axonhub_setup,
    ),
]

_BY_NAME = {t.name: t for t in GATEWAYS}
FIXES = [
    replace(
        _BY_NAME["litellm"],
        name="litellm+fix",
        base="litellm",
        label="LiteLLM with cancel_on_disconnect",
        kind="fix",
        files={"/app/config.yaml": _LITELLM + "general_settings:\n  cancel_on_disconnect: true\n"},
        setting="general_settings.cancel_on_disconnect: true",
    ),
    replace(
        _BY_NAME["kong"],
        name="kong+fix",
        base="kong",
        label="Kong with lua_check_client_abort",
        kind="fix",
        env={**_BY_NAME["kong"].env, "KONG_NGINX_PROXY_LUA_CHECK_CLIENT_ABORT": "on"},
        setting="KONG_NGINX_PROXY_LUA_CHECK_CLIENT_ABORT=on",
    ),
    replace(
        _BY_NAME["apisix"],
        name="apisix+fix",
        base="apisix",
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
