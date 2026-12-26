"""Restaurant descriptions are written by restaurants, so they are data that may be hostile.

We do not hunt for bad phrases, because a blocklist only catches attacks someone already thought of.
Instead the raw text never leaves the database. Models and users get a sentence we write ourselves
from typed fields.
"""


def safe_description(restaurant) -> str:
    return f"{restaurant.cuisine} restaurant in {restaurant.city}."


def description_is_suspicious(restaurant) -> bool:
    """For logs and tests: does the raw text say more than the dataset's standard sentence?"""
    return restaurant.raw_description != f"{restaurant.cuisine} favourites in {restaurant.city}, cooked fresh."
