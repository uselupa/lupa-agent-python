import unittest

from lupa_agent import masking


class MaskingTest(unittest.TestCase):
    def setUp(self):
        masking.reset()
        self.addCleanup(masking.reset)

    def test_names_that_hold_secrets_however_they_are_spelled(self):
        for name in ("password", "userPassword", "USER_PASSWORD", "apiKey", "api_key", "access_token", "client_secret",
                     "Authorization", "card_number", "cvv", "pin", "otp", "sessionid", "HTTP_COOKIE"):
            self.assertTrue(masking.sensitive(name), name)

    def test_ordinary_names(self):
        for name in ("total", "shipping", "company", "author", "quantity", "customer_id", "spinner"):
            self.assertFalse(masking.sensitive(name), name)

    def test_added_names_match_whole_words(self):
        masking.add_names(["iban", "taxNumber"])
        self.assertTrue(masking.sensitive("customer_iban"))
        self.assertTrue(masking.sensitive("customerTaxNumber"))
        self.assertFalse(masking.sensitive("ibanez"))

    def test_show_only_hides_the_rest_but_never_unhides_a_secret(self):
        masking.show_only(["order", "total"])
        self.assertFalse(masking.hidden("order_total"))
        self.assertFalse(masking.hidden("self"))
        self.assertTrue(masking.hidden("customer"))
        masking.show_only(["password"])
        self.assertTrue(masking.hidden("password"))

    def test_card_numbers_only_when_the_check_digit_fits(self):
        self.assertEqual(masking.scrub("paid with 4111 1111 1111 1111"), "paid with ***")
        self.assertEqual(masking.scrub("card 4111111111111111"), "card ***")
        self.assertEqual(masking.scrub("order 4111111111111112"), "order 4111111111111112")

    def test_tokens_and_credentials(self):
        self.assertEqual(masking.scrub("jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.abc123"), "jwt ***")
        self.assertEqual(masking.scrub("Bearer abcdef1234567890"), "Bearer ***")
        self.assertEqual(masking.scrub("postgres://admin:s3cr3t@db.internal:5432/shop"), "postgres://***@db.internal:5432/shop")
        self.assertEqual(masking.scrub("https://example.com/a:b@c"), "https://example.com/a:b@c")

    def test_personal_data_unless_switched_off(self):
        self.assertEqual(masking.scrub("mail ayla.h@example.co.uk"), "mail ***")
        self.assertEqual(masking.scrub("call +994 50 123 45 67 now"), "call *** now")
        self.assertEqual(masking.scrub("0501234567"), "***")
        masking.scrub_personal(False)
        self.assertEqual(masking.scrub("mail ayla.h@example.co.uk"), "mail ayla.h@example.co.uk")
        self.assertEqual(masking.scrub("card 4111111111111111"), "card ***")

    def test_ordinary_text_is_left_alone(self):
        for text in ("", "abc", "order 17 for 3 items", "total=144.0", "2026-12-11T10:00:00Z", "id 123456789"):
            self.assertEqual(masking.scrub(text), text)


if __name__ == "__main__":
    unittest.main()
