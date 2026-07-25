import unittest

from webhook_payload import PayloadValidationError, validate_webhook_payload

DEFAULTS = {
    "default_umo": "telegram:GroupMessage:123",
    "allow_dynamic_target": False,
    "max_message_length": 100,
    "max_images": 2,
}


class WebhookPayloadTests(unittest.TestCase):
    def validate(self, payload, **overrides):
        options = DEFAULTS | overrides
        return validate_webhook_payload(payload, **options)

    def test_accepts_text_and_images(self):
        result = self.validate(
            {
                "message": "  build passed  ",
                "image_urls": ["https://example.com/status.png"],
            }
        )

        self.assertEqual(result.message, "build passed")
        self.assertEqual(
            result.image_urls,
            ("https://example.com/status.png",),
        )
        self.assertEqual(result.target_umo, DEFAULTS["default_umo"])

    def test_accepts_common_message_fields(self):
        for field in ("message", "text", "content"):
            with self.subTest(field=field):
                self.assertEqual(self.validate({field: "hello"}).message, "hello")

    def test_rejects_empty_payload(self):
        with self.assertRaisesRegex(PayloadValidationError, "不能同时为空"):
            self.validate({})

    def test_rejects_overlong_message_with_413(self):
        with self.assertRaises(PayloadValidationError) as caught:
            self.validate({"message": "x" * 101})

        self.assertEqual(caught.exception.status_code, 413)

    def test_rejects_invalid_image_url(self):
        with self.assertRaisesRegex(PayloadValidationError, "http/https"):
            self.validate({"image_urls": ["file:///tmp/private.png"]})

    def test_rejects_dynamic_target_by_default(self):
        with self.assertRaises(PayloadValidationError) as caught:
            self.validate(
                {
                    "message": "hello",
                    "umo": "discord:GroupMessage:456",
                }
            )

        self.assertEqual(caught.exception.status_code, 403)

    def test_accepts_dynamic_target_when_enabled(self):
        result = self.validate(
            {
                "message": "hello",
                "umo": "discord:GroupMessage:456",
            },
            allow_dynamic_target=True,
        )

        self.assertEqual(result.target_umo, "discord:GroupMessage:456")

    def test_dynamic_target_mode_falls_back_to_default(self):
        result = self.validate(
            {"message": "hello"},
            allow_dynamic_target=True,
        )

        self.assertEqual(result.target_umo, DEFAULTS["default_umo"])

    def test_requires_a_target(self):
        with self.assertRaises(PayloadValidationError) as caught:
            self.validate({"message": "hello"}, default_umo="")

        self.assertEqual(caught.exception.status_code, 503)


if __name__ == "__main__":
    unittest.main()
