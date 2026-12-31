"""Import the public Recipe JSON-LD published on Cookidoo recipe pages."""

import html
import json
import re
from html.parser import HTMLParser
from urllib.parse import urlparse


_HOSTS = {
    "cookidoo.de", "cookidoo.at", "cookidoo.ch", "cookidoo.com",
    "cookidoo.co.uk", "cookidoo.com.au", "cookidoo.fr", "cookidoo.es",
    "cookidoo.it", "cookidoo.nl", "cookidoo.thermomix.com",
}
_PATH = re.compile(r"^/recipes/recipe/([a-zA-Z]{2}-[a-zA-Z]{2})/r\d+/?$")
_UNITS = (
    "Päckchen", "Packungen", "Packung", "Prisen", "Prise", "Stück",
    "Esslöffel", "Teelöffel", "EL", "TL", "kg", "mg", "g", "ml", "cl", "dl", "l",
)
_AMOUNT = r"(?:\d+(?:[.,]\d+)?(?:\s+\d+/\d+)?|\d+/\d+|[½¼¾⅓⅔⅛])"
_PREFIX = re.compile(
    rf"^({_AMOUNT})(?:\s*[-–]\s*({_AMOUNT}))?(?:\s+|$)(.*)$"
)
_UNIT = re.compile(r"^(" + "|".join(map(re.escape, _UNITS)) + r")(?:\s+|$)(.*)$", re.I)
_EN_UNITS = (
    "fl oz", "fluid ounces", "fluid ounce", "tablespoons", "tablespoon",
    "teaspoons", "teaspoon", "bottles", "bottle", "cups", "cup", "tbsp",
    "tsp", "lbs", "lb", "oz", "kg", "mg", "ml", "g", "l",
)
_EN_UNIT = re.compile(r"^(" + "|".join(map(re.escape, _EN_UNITS)) + r")(?:\s+|$)(.*)$", re.I)
_EN_PREPARATION = re.compile(
    r"^(freshly squeezed|finely chopped|roughly chopped|finely grated|"
    r"freshly grated|thinly sliced|diced|chopped|grated|melted|chilled|softened)\s+(.+)$",
    re.I,
)
_EN_PLURALS = {
    "lemons": "lemon", "limes": "lime", "eggs": "egg", "onions": "onion",
    "apples": "apple", "tomatoes": "tomato", "potatoes": "potato",
}
_QUALIFIER = re.compile(
    r"^(?:glatt|griffig|gerieben|gehackt|fein gehackt|grob gehackt|"
    r"geschmolzen|zimmerwarm|weich|zerkleinert|in Scheiben|in Würfeln|Größe\s+[A-Z]+)\b",
    re.I,
)


def is_cookidoo_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
        return (
            parsed.scheme == "https"
            and parsed.hostname in _HOSTS | {"www." + host for host in _HOSTS}
            and parsed.username is None
            and parsed.password is None
            and parsed.port in (None, 443)
            and bool(_PATH.fullmatch(parsed.path))
        )
    except ValueError:
        return False


class _JsonLdParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.scripts: list[str] = []
        self._active = False

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "script":
            self._active = (dict(attrs).get("type") or "").lower() == "application/ld+json"

    def handle_data(self, data):
        if self._active:
            self.scripts.append(data)

    def handle_endtag(self, tag):
        if tag.lower() == "script":
            self._active = False


class _IngredientParser(HTMLParser):
    """Read the public component fields, which contain notes absent from JSON-LD."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.ingredients: list[dict[str, str]] = []
        self._current: dict[str, str] | None = None
        self._field: str | None = None
        self._span_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag == "recipe-ingredient":
            self._current = {}
        elif tag == "span" and self._current is not None:
            if self._field:
                self._span_depth += 1
                return
            classes = (dict(attrs).get("class") or "").split()
            for field in ("name", "amount", "description"):
                if "recipe-ingredient__" + field in classes:
                    self._field = field
                    self._span_depth = 1
                    self._current[field] = ""
                    break

    def handle_data(self, data):
        if self._current is not None and self._field:
            self._current[self._field] += data

    def handle_endtag(self, tag):
        if tag == "span" and self._field:
            self._span_depth -= 1
            if self._span_depth == 0:
                self._field = None
        elif tag == "recipe-ingredient" and self._current is not None:
            fields = {key: " ".join(value.split()) for key, value in self._current.items()}
            if fields.get("name"):
                self.ingredients.append(fields)
            self._current = None
            self._field = None
            self._span_depth = 0


def _recipes(value):
    if isinstance(value, list):
        for entry in value:
            yield from _recipes(entry)
    elif isinstance(value, dict):
        types = value.get("@type", [])
        if isinstance(types, str):
            types = [types]
        if not isinstance(types, list):
            types = []
        if "Recipe" in types:
            yield value
        if "@graph" in value:
            yield from _recipes(value["@graph"])
        if "mainEntity" in value:
            yield from _recipes(value["mainEntity"])


def _minutes(value) -> int:
    if not isinstance(value, str):
        return 0
    match = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", value, re.I)
    if not match:
        return 0
    days, hours, minutes, seconds = (int(part or 0) for part in match.groups())
    return days * 1440 + hours * 60 + minutes + (seconds + 59) // 60


def parse_german_ingredient(value: str) -> dict:
    """Keep preparation and size in the recipe-item description."""
    original = html.unescape(value).strip()
    text = original
    parts = []
    match = _PREFIX.match(text)
    if match:
        parts.append(match.group(1) + ("–" + match.group(2) if match.group(2) else ""))
        text = match.group(3).strip()
        unit = _UNIT.match(text)
        if unit:
            parts[-1] += " " + unit.group(1)
            text = unit.group(2).strip()
    # Parentheses and comma-separated notes are preserved in full.
    split = re.search(r"\s*\(|,\s*", text)
    if split:
        note = text[split.start():].strip(" ,")
        if note.startswith("(") and note.endswith(")") and note.count("(") == 1:
            note = note[1:-1].strip()
        parts.append(note)
        text = text[:split.start()].strip()
    else:
        # Also recognize common preparation notes without punctuation.
        for word in re.finditer(r"\s+", text):
            suffix = text[word.end():]
            if _QUALIFIER.match(suffix) or suffix.lower().startswith("zum "):
                parts.append(suffix)
                text = text[:word.start()].strip()
                break
    if text.casefold() == "staubzucker":
        text = "Puderzucker"
    optional = bool(re.search(r"\b(?:optional|wahlweise)\b", " ".join(parts), re.I))
    return {
        "name": (text or original)[:128],
        "description": ", ".join(parts),
        "optional": optional,
    }


def parse_english_ingredient(value: str) -> dict:
    """Preserve English amounts and preparation notes without translating them."""
    original = html.unescape(value).strip()
    text = original
    parts = []
    match = _PREFIX.match(text)
    if match:
        parts.append(match.group(1) + ("–" + match.group(2) if match.group(2) else ""))
        text = match.group(3).strip()
        unit = _EN_UNIT.match(text)
        if unit:
            parts[-1] += " " + unit.group(1)
            text = unit.group(2).strip()
    prep = _EN_PREPARATION.match(text)
    if prep:
        parts.append(prep.group(1))
        text = prep.group(2)
    split = re.search(r"\s*\(|,\s*", text)
    if split:
        note = text[split.start():].strip(" ,")
        if note.startswith("(") and note.endswith(")") and note.count("(") == 1:
            note = note[1:-1].strip()
        parts.append(note)
        text = text[:split.start()].strip()
    text = _EN_PLURALS.get(text.casefold(), text)
    return {
        "name": (text or original)[:128],
        "description": ", ".join(parts),
        "optional": bool(re.search(r"\boptional\b", " ".join(parts), re.I)),
    }


def _component_item(fields: dict[str, str], language: str) -> dict:
    parse = parse_german_ingredient if language == "de" else parse_english_ingredient
    item = parse(fields["name"])
    item["description"] = ", ".join(
        part for part in (fields.get("amount"), item["description"], fields.get("description"))
        if part
    )
    item["optional"] = item["optional"] or bool(
        re.search(r"\b(?:optional|wahlweise)\b", item["description"], re.I)
    )
    return item


def _image(value) -> str | None:
    if isinstance(value, list):
        return next((url for entry in value if (url := _image(entry))), None)
    if isinstance(value, dict):
        return _image(value.get("url") or value.get("contentUrl"))
    if isinstance(value, str):
        try:
            parsed = urlparse(value)
            if parsed.scheme in ("https", "http") and parsed.hostname:
                return value
        except ValueError:
            pass
    return None


def _instructions(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(filter(None, (_instructions(entry) for entry in value)))
    if isinstance(value, dict):
        return _instructions(value.get("itemListElement") or value.get("text") or value.get("steps"))
    return ""


def parse_cookidoo_html(url: str, page: str) -> dict | None:
    """Return public recipe fields, or None to allow the normal importer to run."""
    if not is_cookidoo_url(url):
        return None
    parser = _JsonLdParser()
    parser.feed(page)
    components = _IngredientParser()
    components.feed(page)
    for script in parser.scripts:
        try:
            data = json.loads(script)
        except (ValueError, RecursionError):
            continue
        for recipe in _recipes(data):
            name = recipe.get("name")
            ingredients = recipe.get("recipeIngredient")
            if not isinstance(name, str) or not name.strip() or not isinstance(ingredients, list):
                continue
            language = str(recipe.get("inLanguage") or _PATH.fullmatch(urlparse(url).path).group(1))
            language = language.lower().replace("_", "-").split("-")[0]
            if language not in ("de", "en"):
                return None  # Let the existing multilingual importer handle other languages.
            items = {}
            use_components = len(components.ingredients) == len(ingredients)
            for index, entry in enumerate(ingredients):
                if isinstance(entry, str) and entry.strip():
                    if use_components:
                        item = _component_item(components.ingredients[index], language)
                    else:
                        parse = parse_german_ingredient if language == "de" else parse_english_ingredient
                        item = parse(entry)
                    items[html.unescape(entry).strip()] = item
            if not items:
                continue
            yields = recipe.get("recipeYield")
            if isinstance(yields, list):
                yields = yields[0] if yields else ""
            number = re.search(r"\d+", str(yields or ""))
            return {
                "recipe": {
                    "id": None, "name": html.unescape(name).strip()[:128],
                    "description": _instructions(recipe.get("recipeInstructions")),
                    "time": _minutes(recipe.get("totalTime")),
                    "prep_time": _minutes(recipe.get("prepTime")),
                    "cook_time": _minutes(recipe.get("cookTime")),
                    "yields": int(number.group()) if number else 0,
                    "photo": _image(recipe.get("image")), "source": url,
                },
                "items": items,
            }
    return None
