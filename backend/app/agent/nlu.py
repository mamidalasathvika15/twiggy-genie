"""Plain-code reading of a message: the facts that safety rules depend on, plus slots for the offline engine.

English and common Hinglish. The language model may understand more than this. It is never trusted
with less: allergens, diet, spending limits and yes/no found here are applied in code.
"""

import re
from dataclasses import dataclass, field

from ..services import guardrails
from ..services.catalog import query_tokens

NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
           "ten": 10, "ek": 1, "do": 2, "teen": 3, "char": 4, "paanch": 5, "dozen": 12, "couple": 2}  # fmt: skip
_NUM = r"(\d{1,3}|" + "|".join(NUMBERS) + r")"

DISH_WORDS = {
    "aloo", "paratha", "bhel", "puri", "butter", "chicken", "chettinad", "kathi", "roll", "chilli", "paneer",
    "chocolate", "brownie", "chole", "bhature", "crab", "masala", "dabeli", "dal", "makhani", "egg", "biryani",
    "fried", "rice", "fish", "fry", "custard", "fruit", "grilled", "bowl", "gulab", "jamun", "hyderabadi", "idli",
    "sambar", "jeera", "kadai", "kung", "pao", "lemon", "dosa", "medu", "vada", "millet", "khichdi", "mutton",
    "mysore", "tikka", "salad", "pani", "pav", "bhaji", "peanut", "chikki", "prawn", "quinoa", "rasmalai", "rava",
    "upma", "rogan", "josh", "schezwan", "sprout", "chaat", "dum", "curry", "hakka", "noodle", "manchurian", "thali",
}  # fmt: skip
CUISINES = {
    "Chinese": r"chinese|indo[- ]chinese", "South Indian": r"south indian", "North Indian": r"north indian|punjabi",
    "Street Food": r"street food|chaat|snacks?", "Healthy": r"healthy|light|halka|diet food", "Seafood": r"seafood|sea food",
    "Desserts": r"desserts?|sweets?|meetha|mithai|sweet dish",
}  # fmt: skip

_YES = r"(yes|yeah|yep|yup|ya|y|ok|okay|sure|confirm|confirmed|go ahead|place it|place the order|place order|order it|do it|proceed|haan|han|haanji|ji haan|theek hai|thik hai|kar do|kardo|order kar do|book it|sounds good|perfect|done)"
_TRAIL = r"(please|pls|thanks|thank you|now|ji|bhai|yes|yeah|go ahead|place it|place the order|order it|confirm|do it|haan|kar do|kardo|it|i am sure|i'm sure|sure)"
_NO = r"^(no|nope|nah|nahi|nahin|not yet|not now|wait|stop|cancel|cancel it|don'?t( place| order)?( it)?|mat karo|rehne do|leave it|no thanks)\b[ .!]*$"


# "Without paneer" is about an ingredient. Only "allergic to paneer" should rule out all dairy.
_INGREDIENTS = {"paneer", "cheese", "butter", "curd", "ghee", "cream", "crab", "prawn", "prawns", "tofu"}


def _clean(text: str) -> str:
    text = text.lower().replace("’", "'").replace(",", " ").replace("₹", " ₹")
    return " ".join(text.split())


def is_yes(text: str) -> bool:
    """A clear yes and nothing else. 'yes but make it two' is an edit, so it is not a yes."""
    text = re.sub(r"[.!?]+", " ", _clean(text))
    return bool(re.fullmatch(rf"{_YES}( {_TRAIL})*", " ".join(text.split())))


def is_no(text: str) -> bool:
    return bool(re.match(_NO, _clean(text)))


@dataclass
class Parsed:
    text: str
    dish: str = ""
    restaurant: str = ""
    cuisine: str | None = None
    quantity: int | None = None
    max_total: int | None = None
    max_eta: int | None = None
    min_spice: int | None = None
    max_spice: int | None = None
    allergens: list[str] = field(default_factory=list)
    diet_stated: str | None = None  # "I am vegetarian": holds for the whole chat
    diet_request: str | None = None  # "a vegetarian dinner": holds for this request
    edit: str | None = None  # quantity | remove | swap
    action: str | None = None  # track | cancel_order | usual | show_cart | checkout | clear
    adding: bool = False

    @property
    def has_request(self) -> bool:
        return any((self.dish, self.restaurant, self.cuisine, self.max_total, self.max_eta, self.min_spice,
                    self.max_spice is not None, self.diet_request))  # fmt: skip


def _number(raw: str) -> int:
    return int(raw) if raw.isdigit() else NUMBERS[raw]


def parse(message: str) -> Parsed:
    t = _clean(message)
    p = Parsed(text=t)

    # Allergens. "no onion" is a taste, but "allergic to sesame" must be kept even though menus have no such tag.
    listed = r"([a-z][a-z ]*?(?:(?: and | or | aur )[a-z][a-z ]*?)*)"
    for m in re.finditer(rf"allerg(?:ic|y) to {listed}(?=[.;!?]|$| but| so| please| i | under| below)", t):
        p.allergens += guardrails.normalize_allergens(re.split(r" and | or | aur |\s{2,}", m[1]))
    for m in re.finditer(r"\b(?:no|without|avoid|bina|except|minus) ((?:tree )?[a-z]+)(?:(?: and | or | aur )((?:tree )?[a-z]+))?", t):
        p.allergens += [a for a in guardrails.normalize_allergens([x for x in m.groups() if x and x not in _INGREDIENTS]) if a in guardrails.KNOWN_ALLERGENS]
    for m in re.finditer(r"\b((?:tree )?[a-z]+)[- ]free\b|\b((?:tree )?[a-z]+) (?:se |ki )?allergy", t):
        p.allergens += [a for a in guardrails.normalize_allergens([m[1] or m[2]]) if a in guardrails.KNOWN_ALLERGENS]
    p.allergens = sorted(set(p.allergens))

    # Diet
    word = r"(pure veg|vegetarian|veg|jain|eggetarian)"
    if m := re.search(rf"\b(?:i am|i'm|im|main|we are|hum)(?: an?| pure| strictly)* {word}\b", t):
        p.diet_stated = guardrails.normalize_diet(m[1])
    if re.search(r"\bjain\b", t):
        p.diet_request = "jain"
    elif re.search(r"(?<!non )(?<!non-)\b(vegetarian|pure veg)\b", t):
        p.diet_request = "veg"

    # Time first, so "in 30 minutes" is not read as money
    rest = t
    if m := re.search(r"(?:in|within|under|less than|arrives? in)?\s*(\d{1,3})\s*(?:min(?:ute)?s?)\b", rest):
        p.max_eta = int(m[1])
        rest = rest.replace(m[0], " ")
    money = r"(?:rs\.?|₹|inr|rupees)?\s*(\d{2,6})"
    if m := re.search(rf"\b(?:under|below|less than|within|up ?to|max(?:imum)?|budget(?: is| of)?|not more than)\s*{money}|{money}\s*(?:se kam|ke andar|tak|or less|max)", rest):
        p.max_total = int(m[1] or m[2])
        rest = rest.replace(m[0], " ")

    # Spice
    if re.search(r"less spicy|not (too |so |very )?spicy|non[- ]spicy|mild|kam (teekha|tikha|spicy)|no spice", t):
        p.max_spice = 2
    elif re.search(r"\b(spicy|teekha|tikha|masaledar|chatpata|hot and spicy)\b", t):
        p.min_spice = 3

    if m := re.search(r"\bfrom ([a-z][a-z0-9' ]*?)(?= whatever| what| anything| under| for |[.!?]|$)", rest):
        if m[1] not in ("there", "here", "that", "them", "the same place"):
            p.restaurant = m[1].removesuffix("'s").strip()
            rest = rest.replace(m[0], " ")  # "Spice House 7" is a name, not seven of something

    # Quantity and edits
    if m := re.search(rf"\bmake (?:it|that|them) {_NUM}\b|\b{_NUM} kar ?do\b|\bchange (?:it |the quantity )?to {_NUM}\b|\bi want {_NUM} of (?:it|them|those)\b", rest):
        p.edit, p.quantity = "quantity", _number(next(g for g in m.groups() if g))
    elif re.search(r"\b(double it|do plate kar|one more|ek aur)\b", rest):
        p.edit, p.quantity = "quantity", 0  # 0 = relative: one more (or double)
    elif re.search(r"\b(swap|replace|instead of|change the|badal)\b", rest):
        p.edit = "swap"
    elif re.search(r"\b(remove|delete|hata|take out|drop the)\b", rest):
        p.edit = "remove"
    elif m := re.search(rf"\bfor {_NUM}\b(?! rupees)|\b{_NUM} (?:plates?|portions?|servings?|people|log)\b", rest):
        p.quantity = _number(m[1] or m[2])
    elif m := re.search(r"\b(\d{1,2}|two|three|four|five|six|seven|eight|nine|ten) (?=[a-z])", rest):
        p.quantity = _number(m[1])

    # What they asked for
    # In "egg biryani, I'm allergic to egg" only the second "egg" is an allergy, so cut the phrase, not the word.
    food = re.sub(r"(allergic to|allergy to) [a-z ]+|\b(no|without|avoid|bina|except|minus) (tree )?[a-z]+( (and|or|aur) (tree )?[a-z]+)?", " ", t)
    food = re.sub(r"\b[a-z]+ (se |ki )?allergy|\b[a-z]+[- ]free\b", " ", food)
    seen: list[str] = []
    for w in re.findall(r"[a-z]+", food):
        for s in query_tokens(w):
            if s in DISH_WORDS and s not in seen:
                seen.append(s)
    p.dish = " ".join(seen)
    for name, pattern in CUISINES.items():
        if re.search(rf"\b({pattern})\b", t):
            p.cuisine = name
            break

    if p.restaurant:  # the "dosa" in "Dosa Junction 7" is not a dish
        p.dish = " ".join(w for w in p.dish.split() if w not in query_tokens(p.restaurant))

    # Other actions
    if re.search(r"\bcancel\b.*\border|order cancel|cancel (it|kar)", t):
        p.action = "cancel_order"
    elif re.search(r"\b(track|where('s| is) my|status|kahan|kaha hai|how long|when will)\b", t):
        p.action = "track"
    elif re.search(r"\b(usual|same as last|last time|hamesha|order again|reorder)\b", t):
        p.action = "usual"
    elif re.search(r"\b(clear|empty|start over|start again|reset)\b", t):
        p.action = "clear"
    elif re.search(r"\b(checkout|check out|place (the |my )?order|order now|confirm)\b", t) and not p.dish:
        p.action = "checkout"
    elif re.search(r"\b(show|view|what('s| is) in)\b.*\bcart\b", t):
        p.action = "show_cart"
    p.adding = bool(re.search(r"\b(also|add|along with|aur|and also)\b", t))
    return p
