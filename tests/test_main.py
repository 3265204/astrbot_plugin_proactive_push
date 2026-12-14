from __future__ import annotations

import base64
import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path

VALID_API_KEY = "abk_" + ("a" * 43)
PNG_BASE64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8A"
    "AwMCAO+aWQ0AAAAASUVORK5CYII="
)


class FakeLogger:
    def info(self, *_args, **_kwargs):
        pass

    def warning(self, *_args, **_kwargs):
        pass

    def exception(self, *_args, **_kwargs):
        pass


class FakeMessageChain:
    def __init__(self):
        self.messages = []
        self.images = []
        self.base64_images = []
        self.markdown = None

    def message(self, value):
        self.messages.append(value)
        return self

    def url_image(self, value):
        self.images.append(value)
        return self

    def base64_image(self, value):
        self.base64_images.append(value)
        return self

    def use_markdown(self, value):
        self.markdown = value
        return self


class FakeContext:
    def __init__(self):
        self.routes = []
        self.sent = []
        self.send_result = True
        self.send_results = {}

    def register_web_api(self, route, handler, methods, description):
        self.routes.append((route, handler, methods, description))

    async def send_message(self, umo, chain):
        self.sent.append((umo, chain))
        result = self.send_results.get(umo, self.send_result)
        if isinstance(result, BaseException):
            raise result
        return result


class FakeRequest:
    def __init__(self):
        self.headers = {}
        self.client_host = "127.0.0.1"
        self.payload = None
        self.raw_body = b""
        self.username = "admin"

    async def json(self, default=None):
        return self.payload if self.payload is not None else default

    async def body(self):
        return self.raw_body


def _load_plugin_module():
    root = Path(__file__).resolve().parents[1]
    package_name = "webhook_plugin_under_test"

    package = types.ModuleType(package_name)
    package.__path__ = [str(root)]
    sys.modules[package_name] = package

    astrbot = types.ModuleType("astrbot")
    api = types.ModuleType("astrbot.api")
    event = types.ModuleType("astrbot.api.event")
    agents = types.ModuleType("astrbot.api.agents")
    provider = types.ModuleType("astrbot.api.provider")
    star = types.ModuleType("astrbot.api.star")
    web = types.ModuleType("astrbot.api.web")

    class FakeStar:
        def __init__(self, context):
            self.context = context

    api.AstrBotConfig = dict
    api.logger = FakeLogger()
    event.MessageChain = FakeMessageChain
    event.AstrMessageEvent = object
    event.filter = types.SimpleNamespace(
        command=lambda *_args, **_kw: lambda fn: fn,
        on_llm_request=lambda: lambda fn: fn,
        llm_tool=lambda *_args, **_kw: lambda fn: fn,
    )
    provider.ProviderRequest = object

    class FakeTextPart(types.SimpleNamespace):
        def mark_as_temp(self):
            self._no_save = True
            return self

    agents.TextPart = FakeTextPart
    star.Context = FakeContext
    star.Star = FakeStar
    star.register = lambda *_args, **_kwargs: lambda cls: cls

    fake_request = FakeRequest()
    web.request = fake_request
    web.json_response = lambda data, status_code=200, **_kwargs: {
        "status_code": status_code,
        "body": data,
    }
    web.error_response = lambda message, status_code=400, data=None, **_kwargs: {
        "status_code": status_code,
        "body": {"status": "error", "message": message, "data": data},
    }

    sys.modules["astrbot"] = astrbot
    sys.modules["astrbot.api"] = api
    sys.modules["astrbot.api.event"] = event
    sys.modules["astrbot.api.agents"] = agents
    sys.modules["astrbot.api.provider"] = provider
    sys.modules["astrbot.api.star"] = star
    sys.modules["astrbot.api.web"] = web

    spec = importlib.util.spec_from_file_location(
        f"{package_name}.main",
        root / "main.py",
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module, fake_request


PLUGIN_MODULE, FAKE_REQUEST = _load_plugin_module()


class PluginTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        FAKE_REQUEST.headers = {}
        FAKE_REQUEST.payload = None
        FAKE_REQUEST.raw_body = b""
        FAKE_REQUEST.username = "admin"
        self.context = FakeContext()
        self.plugin = PLUGIN_MODULE.ProactivePushPlugin(
            self.context,
            {
                "callback_base_url": "https://astrbot.example.com",
                "astrbot_api_key": VALID_API_KEY,
                "sources": [
                    {
                        "__template_key": "webhook_source",
                        "source_id": "ci",
                        "enabled": True,
                        "target_umo": "telegram:GroupMessage:123",
                        "webhook_token": "test-secret",
                        "message_prefix": "[hook] ",
                        "use_markdown": False,
                    }
                ],
            },
        )

    def test_registers_push_health_and_endpoint_routes(self):
        routes = {route: methods for route, _, methods, _ in self.context.routes}

        self.assertEqual(
            routes["/astrbot_plugin_webhook_receiver/push/<source_id>"],
            ["POST"],
        )
        self.assertEqual(
            routes["/astrbot_plugin_webhook_receiver/health"],
            ["GET"],
        )
        self.assertEqual(
            routes["/astrbot_plugin_webhook_receiver/endpoints"],
            ["GET"],
        )

    def test_migrates_legacy_single_target_config(self):
        source = self.plugin.config["sources"][0]

        self.assertNotIn("target_umo", source)
        self.assertEqual(
            source["target_umos"],
            ["telegram:GroupMessage:123"],
        )

    async def test_pushes_valid_message(self):
        FAKE_REQUEST.headers = {"x-webhook-token": "test-secret"}
        FAKE_REQUEST.payload = {
            "message": "build passed",
            "image_urls": ["https://example.com/status.png"],
        }

        response = await self.plugin.push("ci")

        self.assertEqual(response["status_code"], 200)
        self.assertEqual(response["body"]["source_id"], "ci")
        self.assertEqual(response["body"]["delivered_count"], 1)
        self.assertEqual(len(self.context.sent), 1)
        umo, chain = self.context.sent[0]
        self.assertEqual(umo, "telegram:GroupMessage:123")
        self.assertEqual(chain.messages, ["[hook] build passed"])
        self.assertEqual(chain.images, ["https://example.com/status.png"])
        self.assertFalse(chain.markdown)

    async def test_pushes_one_webhook_to_multiple_targets(self):
        targets = [
            "telegram:GroupMessage:123",
            "discord:GroupMessage:456",
        ]
        self.plugin.config["sources"][0]["target_umos"] = targets
        FAKE_REQUEST.headers = {"x-webhook-token": "test-secret"}
        FAKE_REQUEST.payload = {"message": "fan out"}

        response = await self.plugin.push("ci")

        self.assertEqual(response["status_code"], 200)
        self.assertEqual(response["body"]["delivered_umos"], targets)
        self.assertEqual(response["body"]["delivered_count"], 2)
        self.assertEqual([umo for umo, _ in self.context.sent], targets)
        self.assertIsNot(self.context.sent[0][1], self.context.sent[1][1])
        for _, chain in self.context.sent:
            self.assertEqual(chain.messages, ["[hook] fan out"])

    async def test_pushes_base64_only_without_text_or_url(self):
        FAKE_REQUEST.headers = {"x-webhook-token": "test-secret"}
        FAKE_REQUEST.payload = {"image_base64": PNG_BASE64}

        response = await self.plugin.push("ci")

        self.assertEqual(response["status_code"], 200)
        _, chain = self.context.sent[0]
        self.assertEqual(chain.messages, [])
        self.assertEqual(chain.images, [])
        self.assertEqual(chain.base64_images, [PNG_BASE64])

    async def test_large_base64_image_uses_default_or_configured_size_limit(self):
        # A 6 MiB payload exceeds the old fixed limit but fits the new default.
        encoded = base64.b64encode(b"x" * (6 * 1024 * 1024)).decode("ascii")
        FAKE_REQUEST.headers = {"x-webhook-token": "test-secret"}
        FAKE_REQUEST.payload = {"image_base64": encoded}
        for limit, expected_status in ((None, 200), (1, 413), (8, 200)):
            with self.subTest(limit_mib=limit):
                self.context.sent.clear()
                if limit is not None:
                    self.plugin.config["max_base64_image_mib"] = limit
                response = await self.plugin.push("ci")
                self.assertEqual(response["status_code"], expected_status)
                if expected_status == 200:
                    self.assertEqual(
                        self.context.sent[0][1].base64_images, [encoded]
                    )
                else:
                    self.assertEqual(self.context.sent, [])

    async def test_pushes_mixed_images_to_each_target_after_one_failure(self):
        targets = ["missing:GroupMessage:404", "telegram:GroupMessage:123"]
        self.plugin.config["sources"][0]["target_umos"] = targets
        self.context.send_results[targets[0]] = False
        FAKE_REQUEST.headers = {"x-webhook-token": "test-secret"}
        FAKE_REQUEST.payload = {
            "message": "status",
            "image_urls": ["https://example.com/status.png"],
            "image_base64": [f"data:image/png;base64,{PNG_BASE64}"],
        }

        response = await self.plugin.push("ci")

        self.assertEqual(response["status_code"], 207)
        self.assertEqual(response["body"]["delivered_umos"], [targets[1]])
        self.assertEqual([umo for umo, _ in self.context.sent], targets)
        self.assertIsNot(self.context.sent[0][1], self.context.sent[1][1])
        for _, chain in self.context.sent:
            self.assertEqual(chain.messages, ["[hook] status"])
            self.assertEqual(chain.images, ["https://example.com/status.png"])
            self.assertEqual(chain.base64_images, [PNG_BASE64])

    async def test_rejects_invalid_base64_without_delivering_text(self):
        FAKE_REQUEST.headers = {"x-webhook-token": "test-secret"}
        FAKE_REQUEST.payload = {"message": "status", "image_base64": "invalid!"}

        response = await self.plugin.push("ci")

        self.assertEqual(response["status_code"], 400)
        self.assertEqual(self.context.sent, [])

    async def test_rejects_mixed_images_over_configured_count(self):
        self.plugin.config["max_images"] = 1
        FAKE_REQUEST.headers = {"x-webhook-token": "test-secret"}
        FAKE_REQUEST.payload = {
            "image_urls": ["https://example.com/status.png"],
            "image_base64": PNG_BASE64,
        }

        response = await self.plugin.push("ci")

        self.assertEqual(response["status_code"], 413)
        self.assertEqual(self.context.sent, [])

    async def test_continues_after_one_target_fails(self):
        targets = [
            "missing:GroupMessage:404",
            "telegram:GroupMessage:123",
        ]
        self.plugin.config["sources"][0]["target_umos"] = targets
        self.context.send_results[targets[0]] = False
        FAKE_REQUEST.headers = {"x-webhook-token": "test-secret"}
        FAKE_REQUEST.payload = {"message": "fan out"}

        response = await self.plugin.push("ci")

        self.assertEqual(response["status_code"], 207)
        self.assertTrue(response["body"]["partial"])
        self.assertEqual(response["body"]["delivered_umos"], [targets[1]])
        self.assertEqual([umo for umo, _ in self.context.sent], targets)
        self.assertEqual(
            response["body"]["failed_deliveries"][0]["target_umo"],
            targets[0],
        )

    async def test_reports_when_all_targets_fail(self):
        targets = [
            "invalid:GroupMessage:1",
            "missing:GroupMessage:2",
        ]
        self.plugin.config["sources"][0]["target_umos"] = targets
        self.context.send_results = {
            targets[0]: ValueError("invalid umo"),
            targets[1]: False,
        }
        FAKE_REQUEST.headers = {"x-webhook-token": "test-secret"}
        FAKE_REQUEST.payload = {"message": "fan out"}

        response = await self.plugin.push("ci")

        self.assertEqual(response["status_code"], 502)
        self.assertEqual(
            len(response["body"]["data"]["failed_deliveries"]),
            2,
        )
        self.assertEqual([umo for umo, _ in self.context.sent], targets)

    async def test_rejects_invalid_webhook_token(self):
        FAKE_REQUEST.headers = {"x-webhook-token": "wrong"}
        FAKE_REQUEST.payload = {"message": "must not be delivered"}

        response = await self.plugin.push("ci")

        self.assertEqual(response["status_code"], 401)
        self.assertEqual(self.context.sent, [])

    async def test_each_source_has_an_independent_token(self):
        self.plugin.config["sources"].append(
            {
                "__template_key": "webhook_source",
                "source_id": "monitor",
                "enabled": True,
                "target_umos": ["discord:GroupMessage:456"],
                "webhook_token": "monitor-secret",
                "message_prefix": "[monitor] ",
            }
        )
        FAKE_REQUEST.headers = {"x-webhook-token": "test-secret"}
        FAKE_REQUEST.payload = {"message": "must not be delivered"}

        response = await self.plugin.push("monitor")

        self.assertEqual(response["status_code"], 401)
        self.assertEqual(self.context.sent, [])

    async def test_accepts_plain_text_body(self):
        FAKE_REQUEST.headers = {"x-webhook-token": "test-secret"}
        FAKE_REQUEST.raw_body = "任务完成\n12:30".encode()

        response = await self.plugin.push("ci")

        self.assertEqual(response["status_code"], 200)
        _, chain = self.context.sent[0]
        self.assertEqual(chain.messages, ["[hook] 任务完成\n12:30"])

    async def test_endpoint_page_receives_url_and_headers(self):
        response = await self.plugin.endpoints()

        endpoint = response["body"]["endpoints"][0]
        self.assertEqual(
            endpoint["url"],
            "https://astrbot.example.com/api/v1/plugins/extensions/"
            "astrbot_plugin_webhook_receiver/push/ci",
        )
        self.assertEqual(endpoint["headers"]["X-API-Key"], VALID_API_KEY)
        self.assertEqual(
            endpoint["headers"]["X-Webhook-Token"],
            "test-secret",
        )
        self.assertEqual(
            endpoint["header_lines"],
            f"X-API-Key: {VALID_API_KEY}\nX-Webhook-Token: test-secret",
        )
        self.assertEqual(
            endpoint["plain_body_template"],
            "{title}\n{content}\n{time}",
        )
        self.assertEqual(
            endpoint["target_umos"],
            ["telegram:GroupMessage:123"],
        )

    async def test_api_key_call_cannot_list_other_endpoint_secrets(self):
        FAKE_REQUEST.username = "api_key:external-service"

        response = await self.plugin.endpoints()

        self.assertEqual(response["status_code"], 403)

    async def test_rejects_twelve_character_api_key_prefix(self):
        self.plugin.config["astrbot_api_key"] = "abk_82vVQEGl"

        response = await self.plugin.endpoints()

        self.assertFalse(response["body"]["api_key_configured"])
        self.assertTrue(response["body"]["api_key_invalid"])
        endpoint = response["body"]["endpoints"][0]
        self.assertFalse(endpoint["configured"])
        self.assertIn(
            "完整 AstrBot API Key",
            endpoint["headers"]["X-API-Key"],
        )

    def test_schema_uses_astrbot_list_control_for_targets(self):
        root = Path(__file__).resolve().parents[1]
        schema = json.loads((root / "_conf_schema.json").read_text())
        target_meta = schema["sources"]["templates"]["webhook_source"][
            "items"
        ]["target_umos"]

        self.assertEqual(target_meta["type"], "list")
        self.assertEqual(target_meta["default"], [])


if __name__ == "__main__":
    unittest.main()
