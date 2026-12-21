import unittest

from shadowgauge.provider import check_service


class EndpointSecretTest(unittest.TestCase):
    def test_parse_errors_do_not_echo_url(self):
        secret = "fixture-port"
        for url in (
            f"https://api.example.com:{secret}/v1/chat/completions",
            f"https://{secret}\uff20api.example.com/v1/chat/completions",
        ):
            with self.assertRaises(ValueError) as ctx:
                check_service({"url": url, "model": "m", "key_env": "K", "timeout": 5})
            self.assertNotIn(secret, str(ctx.exception))

    def test_rejects_pasted_credentials_in_service_metadata(self):
        fixture = "sk-" + "x" * 24
        svc = {
            "url": "https://example.invalid/v1/chat/completions",
            "model": "model",
            "key_env": "KEY",
            "timeout": 5,
        }
        for patch in (
            {"url": f"https://example.invalid/{fixture}/chat/completions"},
            {"model": fixture},
            {"key_env": fixture},
            {"model": "line\nbreak"},
        ):
            with self.assertRaises(ValueError) as ctx:
                check_service(svc | patch)
            self.assertNotIn(fixture, str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
