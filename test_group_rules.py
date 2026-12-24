import unittest
from group_rules import classify, relevant, sort_key, rule_link
from account_ads import AccountAds


class RuleReviewTests(unittest.TestCase):
    def classify(self, title="", about="", pins=()):
        return classify(title, about, pins, AccountAds.allowed_rule)

    def test_explicit_admin_permission(self):
        self.assertEqual(self.classify(pins=[(10,"Реклама разрешена.",True)]),("candidate",10))
        self.assertEqual(self.classify(pins=[(10,"Реклама разрешена.",False)]),("unclear",None))
        self.assertEqual(self.classify(about="Реклама разрешена."),("description",None))

    def test_conflicting_rules_fail_closed(self):
        self.assertEqual(self.classify(about="Реклама запрещена.",pins=[(10,"Реклама разрешена.",True)]),("blocked",None))
        self.assertEqual(self.classify(title="Размещение объявлений 500р",pins=[(10,"Реклама разрешена.",True)]),("paid",None))
        self.assertEqual(self.classify(pins=[(10,"Реклама разрешена по согласованию с администратором.",True)]),("unclear",None))
        self.assertEqual(self.classify(pins=[(10,"Продам асфальтную крошку.",True)]),("unclear",None))

    def test_links_and_topic(self):
        self.assertTrue(relevant("Нерудка и вторичка"))
        self.assertFalse(relevant("Семейный чат"))
        self.assertLess(sort_key("Нерудка"),sort_key("Аренда спецтехники"))
        self.assertEqual(rule_link("-100123456","test_group",42),"https://t.me/test_group/42")
        self.assertEqual(rule_link("-100123456",None,42),"https://t.me/c/123456/42")
        self.assertIsNone(rule_link("-123456",None,42))


if __name__=="__main__":
    unittest.main()
