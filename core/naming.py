"""Alphabetical ordering for user-visible names (groups / lists)."""
import unicodedata


def name_sort_key(name: str) -> tuple:
    """Case-insensitive key that keeps accented letters next to their base letter
    (Çanta between C and D, not after Z), so Turkish names sort sensibly."""
    name = name or ""
    folded = unicodedata.normalize("NFKD", name.casefold()).replace("ı", "i")
    base = "".join(c for c in folded if not unicodedata.combining(c))
    return base, name.casefold()
