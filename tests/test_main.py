from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path

VALID_API_KEY = "abk_" + ("a" * 43)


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
        self.markdown = None

    def message(self, value):
        self.messages.append(value)
        return self

    def url_image(self, value):
        self.images.append(value)
        return self

    def use_markdown(self, value):
        self.markdown = value
        return self


class FakeContext:
    def __init__(self):
        self.routes = []
        self.sent = []
        self.send_result = True

    def register_web_api(self, route, handler, methods, description):
        self.routes.append((route, handler, methods, description))

    async def send_message(self, umo, chain):
        self.sent.append((umo, chain))
        return self.send_result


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
    star = types.ModuleType("astrbot.api.star")
    web = types.ModuleType("astrbot.api.web")

    class FakeStar:
        def __init__(self, context):
            self.context = context

    api.AstrBotConfig = dict
    api.logger = FakeLogger()
    event.MessageChain = FakeMessageChain
    star.Context = FakeContext
    star.Star = FakeStar
    star.register = lambda *_args, **_kwargs: lambda cls: cls

    fake_request = FakeRequest()
    web.request = fake_request
    web.json_response = lambda data: {"status_code": 200, "body": data}
    web.error_response = lambda message, status_code=400: {
        "status_code": status_code,
        "body": {"status": "error", "message": message},
    }

    sys.modules["astrbot"] = astrbot
    sys.modules["astrbot.api"] = api
    sys.modules["astrbot.api.event"] = event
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
        self.plugin = PLUGIN_MODULE.WebhookReceiverPlugin(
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

    async def test_pushes_valid_message(self):
        FAKE_REQUEST.headers = {"x-webhook-token": "test-secret"}
        FAKE_REQUEST.payload = {
            "message": "build passed",
            "image_urls": ["https://example.com/status.png"],
        }

        response = await self.plugin.push("ci")

        self.assertEqual(response["status_code"], 200)
        self.assertEqual(response["body"]["source_id"], "ci")
        self.assertEqual(len(self.context.sent), 1)
        umo, chain = self.context.sent[0]
        self.assertEqual(umo, "telegram:GroupMessage:123")
        self.assertEqual(chain.messages, ["[hook] build passed"])
        self.assertEqual(chain.images, ["https://example.com/status.png"])
        self.assertFalse(chain.markdown)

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
                "target_umo": "discord:GroupMessage:456",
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


if __name__ == "__main__":
    unittest.main()
