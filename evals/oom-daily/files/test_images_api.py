import unittest

import images_api as api


class T(unittest.TestCase):
    def test_url_is_signed_and_stable(self):
        a, _ = api.resizer.url("cat-1", 800)
        b, _ = api.resizer.url("cat-1", 800)
        self.assertEqual(a, b)
        self.assertIn("/800/cat-1.webp?sig=", a)

    def test_rate_limit(self):
        self.assertTrue(all(api.allowed("k-free") for _ in range(60)))
        self.assertFalse(api.allowed("k-free"))

    def test_unknown_key(self):
        self.assertFalse(api.allowed("nope"))


if __name__ == "__main__":
    unittest.main()
