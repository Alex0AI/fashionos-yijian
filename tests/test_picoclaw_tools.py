import unittest

from deploy.picoclaw_wardrobe_tools import WardrobeTools


class PicoClawWardrobeTests(unittest.TestCase):
    def setUp(self):
        self.tools = WardrobeTools()

    def test_available_list_hides_laundry(self):
        result = self.tools.call("list_items", {"category": "top"})
        self.assertEqual([item["id"] for item in result["items"]], ["jkt-17"])

    def test_lookup_requires_exact_id(self):
        result = self.tools.call("get_item", {"item_id": "pnt-58"})
        self.assertEqual(result["item"]["color"], "深蓝")
        self.assertFalse(self.tools.call("get_item", {"item_id": "pnt-5"})["found"])

    def test_outfit_uses_fixture_and_real_ranker(self):
        result = self.tools.call("suggest_look", {"occasion": "商务见面", "anchor_id": "jkt-17"})
        self.assertEqual([item["id"] for item in result["items"]], ["jkt-17", "pnt-58", "sho-31"])
        self.assertEqual(self.tools.call("suggest_look", {"occasion": "商务见面", "anchor_id": "jkt-04"}),
                         {"found": False, "items": []})

    def test_rejects_mutation_and_unknown_parameters(self):
        for name, arguments in (("delete_item", {"item_id": "jkt-17"}),
                                ("get_item", {"item_id": "jkt-17", "path": "/etc/passwd"}),
                                ("list_items", {"category": "all"})):
            with self.subTest(name=name, arguments=arguments), self.assertRaises(ValueError):
                self.tools.call(name, arguments)
        self.assertTrue(self.tools.call("get_item", {"item_id": "jkt-17"})["found"])
