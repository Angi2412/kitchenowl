import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.service.cookidoo_scraping import (
    is_cookidoo_url,
    parse_cookidoo_html,
    parse_english_ingredient,
    parse_german_ingredient,
)

URL = "https://cookidoo.de/recipes/recipe/de-DE/r85294"
EN_URL = "https://cookidoo.thermomix.com/recipes/recipe/en-US/r279902"


def page(recipe):
    return '<script type="application/ld+json">' + json.dumps(recipe) + "</script>"


class CookidooTests(unittest.TestCase):
    def test_url_validation(self):
        self.assertTrue(is_cookidoo_url(URL + "?example=1"))
        self.assertTrue(is_cookidoo_url(EN_URL))
        for url in (
            "https://cookidoo.de.evil.example/recipes/recipe/de-DE/r85294",
            "https://cookidoo.de@127.0.0.1/recipes/recipe/de-DE/r85294",
            "http://cookidoo.de/recipes/recipe/de-DE/r85294",
            "https://cookidoo.de/other",
            "https://cookidoo.thermomix.com.evil.example/recipes/recipe/en-US/r279902",
        ):
            self.assertFalse(is_cookidoo_url(url))

    def test_ingredients(self):
        cases = [
            ("5 Eier (Größe M)", "Eier", "5, Größe M"),
            ("120 g Weizenmehl, glatt", "Weizenmehl", "120 g, glatt"),
            ("2 TL Zitronenschale, gerieben", "Zitronenschale", "2 TL, gerieben"),
            ("2 EL Staubzucker", "Puderzucker", "2 EL"),
            ("1 Prise Salz", "Salz", "1 Prise"),
            ("100 g Butter, geschmolzen", "Butter", "100 g, geschmolzen"),
            ("Salz", "Salz", ""),
            ("2 EL Puderzucker zum Bestreuen", "Puderzucker", "2 EL, zum Bestreuen"),
        ]
        for raw, name, description in cases:
            with self.subTest(raw=raw):
                result = parse_german_ingredient(raw)
                self.assertEqual(result["name"], name)
                self.assertEqual(result["description"], description)
        self.assertTrue(parse_german_ingredient("2 EL Rosinen (optional)")["optional"])

    def test_recipe_graph_and_missing_instructions(self):
        data = {"@graph": [
            {"@type": "AggregateRating"},
            {"@type": "Recipe", "name": "Test", "inLanguage": "de-DE",
             "totalTime": "PT1H5M", "recipeYield": "4 Portionen",
             "image": {"url": "https://example.com/image.jpg"},
             "recipeIngredient": ["5 Eier (Größe M)"]},
        ]}
        result = parse_cookidoo_html(URL, page(data))
        self.assertEqual(result["recipe"]["time"], 65)
        self.assertEqual(result["recipe"]["yields"], 4)
        self.assertEqual(result["recipe"]["source"], URL)
        self.assertEqual(result["recipe"]["description"], "")
        self.assertEqual(result["items"]["5 Eier (Größe M)"]["name"], "Eier")

    def test_invalid_or_other_language_falls_back(self):
        self.assertIsNone(parse_cookidoo_html(URL, '<script type="application/ld+json">{</script>'))
        self.assertIsNone(parse_cookidoo_html(URL, page({
            "@type": "Recipe", "name": "Cake", "inLanguage": "fr-FR",
            "recipeIngredient": ["2 œufs"],
        })))

    def test_english_ingredients(self):
        cases = [
            ("2 lemons", "lemon", "2"),
            ("8 oz sugar", "sugar", "8 oz"),
            ("12 oz freshly squeezed lemon juice", "lemon juice", "12 oz, freshly squeezed"),
            ("2 bottles champagne, chilled", "champagne", "2 bottles, chilled"),
            ("1 tbsp butter (softened)", "butter", "1 tbsp, softened"),
        ]
        for raw, name, description in cases:
            with self.subTest(raw=raw):
                result = parse_english_ingredient(raw)
                self.assertEqual(result["name"], name)
                self.assertEqual(result["description"], description)

    def test_english_component_notes_are_not_lost(self):
        data = {
            "@type": "Recipe", "name": "Lemon Champagne", "inLanguage": "en-US",
            "totalTime": "PT50M", "recipeYield": "12 portions",
            "image": "https://example.com/image.jpg",
            "recipeIngredient": ["2 lemons", "12 oz freshly squeezed lemon juice"],
        }
        markup = """
        <recipe-ingredient>
          <span class="recipe-ingredient__name">lemons</span>
          <span class="recipe-ingredient__description">thin peel only, no pith</span>
          <span class="recipe-ingredient__amount">2</span>
        </recipe-ingredient>
        <recipe-ingredient>
          <span class="recipe-ingredient__name">freshly squeezed lemon juice</span>
          <span class="recipe-ingredient__description">(approx. 12 lemons)</span>
          <span class="recipe-ingredient__amount">12 oz</span>
        </recipe-ingredient>
        """
        result = parse_cookidoo_html(EN_URL, page(data) + markup)
        self.assertEqual(result["recipe"]["name"], "Lemon Champagne")
        self.assertEqual(result["recipe"]["time"], 50)
        self.assertEqual(result["recipe"]["yields"], 12)
        self.assertEqual(result["items"]["2 lemons"]["name"], "lemon")
        self.assertEqual(result["items"]["2 lemons"]["description"], "2, thin peel only, no pith")
        self.assertEqual(result["items"]["12 oz freshly squeezed lemon juice"]["description"],
                         "12 oz, freshly squeezed, (approx. 12 lemons)")

    def test_missing_image_and_nested_instructions(self):
        result = parse_cookidoo_html(URL, page({
            "@type": "Recipe", "name": "Test", "recipeIngredient": ["Salz"],
            "recipeInstructions": [{"@type": "HowToSection", "itemListElement": [
                {"@type": "HowToStep", "text": "Schritt eins"},
                {"@type": "HowToStep", "text": "Schritt zwei"},
            ]}],
        }))
        self.assertIsNone(result["recipe"]["photo"])
        self.assertEqual(result["recipe"]["description"], "Schritt eins\nSchritt zwei")

    def test_existing_item_is_reused_by_url_import(self):
        from app.service import recipe_scraping

        html = page({
            "@type": "Recipe", "name": "Test", "inLanguage": "de-DE",
            "recipeIngredient": ["5 Eier (Größe M)"],
        })
        manager = SimpleNamespace(
            send_request=lambda *args: SimpleNamespace(status_code=200, text=html)
        )
        item = SimpleNamespace(obj_to_dict=lambda: {"id": 42, "name": "Eier"})
        with patch.object(recipe_scraping, "request_manager", manager), patch.object(
            recipe_scraping.Item, "find_by_name", return_value=item
        ) as find:
            result = recipe_scraping.scrape(URL, SimpleNamespace(id=1))
        find.assert_called_once_with(1, "Eier")
        self.assertEqual(result["items"]["5 Eier (Größe M)"]["id"], 42)
        self.assertEqual(result["items"]["5 Eier (Größe M)"]["description"], "5, Größe M")
