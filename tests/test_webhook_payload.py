import base64
import unittest

from webhook_payload import (
    PayloadValidationError,
    validate_webhook_payload,
)

PNG_BASE64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8A"
    "AwMCAO+aWQ0AAAAASUVORK5CYII="
)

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

    def test_accepts_base64_only_as_string_or_array(self):
        for value in (PNG_BASE64, [PNG_BASE64]):
            with self.subTest(value_type=type(value).__name__):
                result = self.validate({"image_base64": value})
                self.assertEqual(result.image_base64, (PNG_BASE64,))
                self.assertEqual(result.message, "")
                self.assertEqual(result.image_urls, ())

    def test_normalizes_data_url_and_allows_mixed_images(self):
        result = self.validate(
            {
                "message": "status",
                "image_urls": ["https://example.com/status.png"],
                "image_base64": [f"data:image/png;base64,{PNG_BASE64}"],
            }
        )
        self.assertEqual(result.image_base64, (PNG_BASE64,))
        self.assertEqual(result.image_urls, ("https://example.com/status.png",))

    def test_base64_absent_null_or_empty_array_preserves_text_requests(self):
        for value in (None, []):
            with self.subTest(value=value):
                result = self.validate({"message": "hello", "image_base64": value})
                self.assertEqual(result.message, "hello")
                self.assertEqual(result.image_base64, ())

    def test_rejects_invalid_base64_types_encoding_and_data_urls(self):
        invalid_values = (
            123,
            {},
            [None],
            "",
            "   ",
            "not-base64!",
            "中文",
            "aGVsbG8",  # Missing padding.
            "base64://" + PNG_BASE64,
            "data:image/png;base64,",
            "data:image/png;base64",
            "data:image/;base64," + PNG_BASE64,
            "data:text/plain;base64," + PNG_BASE64,
            "data:image/png," + PNG_BASE64,
        )
        for value in invalid_values:
            with self.subTest(value=value):
                with self.assertRaises(PayloadValidationError) as caught:
                    self.validate({"message": "hello", "image_base64": value})
                self.assertEqual(caught.exception.status_code, 400)

    def test_url_and_base64_images_share_count_limit(self):
        payloads = (
            {"image_base64": [PNG_BASE64] * 3},
            {
                "image_urls": ["https://example.com/status.png"] * 2,
                "image_base64": PNG_BASE64,
            },
        )
        for payload in payloads:
            with self.subTest(fields=list(payload)):
                with self.assertRaises(PayloadValidationError) as caught:
                    self.validate(payload)
                self.assertEqual(caught.exception.status_code, 413)

    def test_zero_image_limit_also_disables_base64(self):
        with self.assertRaises(PayloadValidationError) as caught:
            self.validate({"image_base64": PNG_BASE64}, max_images=0)
        self.assertEqual(caught.exception.status_code, 413)

    def test_base64_decoded_size_limit(self):
        # The first over-limit case has the same encoded length as the limit;
        # the second also exercises the check before decoding.
        max_bytes = 1024 * 1024
        for extra in (0, 1, 3):
            with self.subTest(extra_bytes=extra):
                encoded = base64.b64encode(
                    b"x" * (max_bytes + extra)
                ).decode("ascii")
                if extra == 0:
                    result = self.validate(
                        {"image_base64": encoded}, max_base64_image_mib=1
                    )
                    self.assertEqual(result.image_base64, (encoded,))
                else:
                    with self.assertRaises(PayloadValidationError) as caught:
                        self.validate(
                            {"image_base64": encoded}, max_base64_image_mib=1
                        )
                    self.assertEqual(caught.exception.status_code, 413)
                    self.assertIn("1 MiB", caught.exception.message)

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
