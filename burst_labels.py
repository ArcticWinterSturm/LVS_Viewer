#!/usr/bin/env python3
"""
burst_labels.py — Burst-Weighted Photo Labeling
AGPL v3 · ArcticWinter

Given 2–26 Florence captions from one burst, produce 12–16 discriminative
keywords for a selected frame. Pure string processing — no ML, no network.

Pipeline (see burst_label_design.md):
    hesitancy strip → tokenize/compound → burst frequency table
    → burst-TF-IDF weighting with category boosts/suppressors
    → top 12–16 pick with relaxation passes.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from typing import List, Optional

# ═══════════════════════════════════════════════════════════════════════════
# Word lists
# ═══════════════════════════════════════════════════════════════════════════

STOP_WORDS = set("""
the a an this that these those it its there here is are was were be been being
have has had do does did will would can could shall should may might must to of
in on at by for with without from into through during and but or nor not yet so
because although while since if as than then just also only very too quite
rather about above across after again against all along already among another
any anyone anything anyway around back became become becomes becoming before
behind below beneath beside between beyond both came cannot case cases certain
certainly clearly come different done down each either else enough even ever
every everyone everything everywhere fact facts far felt few find finds first
four full fully further gave general generally get gets give given gives go
going got had hardly he her here hers herself him himself his how however i
important interest itself keep keeps kind know known knows large largely last
later latter least less let lets like likely longer longest made make making
many me member members mr mrs much must my myself necessary need needs never
new newer newest next no nobody non noone nor normally nothing now nowhere
number numbers off often once one onto order other others our out over own part
parts per perhaps possible present problem problems put puts really said same
saw say says second seconds see seem seemed seeming seems seen self selves
sense several she should show showed shown shows significantly similar
similarly somebody somehow someone something sometime sometimes somewhere state
states still such sure take taken takes tell their them themselves therefore
they thing things think thinks third though throughout thus time times today
together top toward towards true truly try trying two under unless until up
upon us use used uses using value various way ways we well went what whatever
when where whether which who whole whose why within work worked working works
year years you your yours yourself yourselves
""".split())

# Hedge residue → ×0.1
HEDGE_RESIDUE = {"appears", "seems", "suggests", "perhaps", "possibly",
                 "apparently", "likely", "probably", "appear", "seem"}

GENERIC_ADJ = {"beautiful", "nice", "pretty", "lovely", "good", "great",
               "amazing", "stunning", "gorgeous", "wonderful", "interesting"}

AGE_WORDS = {"young", "old", "elderly", "teenage", "middle-aged", "adult",
             "twenties", "thirties", "forties", "mid-twenties", "20-year-old",
             "30-year-old", "teen", "youthful"}

SKIN_WORDS = {"light-skinned", "dark-skinned", "fair", "fair-skinned", "tan",
              "tanned", "pale-skinned", "olive-skinned"}

NUMBER_WORDS = {"one", "two", "three", "four", "five", "six", "seven", "eight",
                "nine", "ten", "several", "many", "few", "couple", "single",
                "multiple", "numerous", "dozen"}

COLORS = {"red", "blue", "green", "white", "black", "yellow", "purple", "pink",
          "orange", "brown", "gray", "grey", "gold", "golden", "silver",
          "beige", "cream", "navy", "teal", "maroon", "turquoise", "violet"}

DIRECTIONAL = {"left", "right", "center", "centre", "facing", "behind",
               "front", "above", "below", "beside", "profile", "side-on",
               "low-angle", "high-angle", "full-body", "close-up",
               "looking-away", "looking-at-camera", "facing-away",
               "back-to-camera", "overhead", "eye-level"}

TECH_PHOTO = {"blurry", "blurred", "sharp", "high-quality", "high-iso",
              "shallow", "bokeh", "lens", "exposure", "overexposed",
              "underexposed", "grainy", "noise", "noisy", "motion-blur",
              "long-exposure", "aperture", "shutter-speed", "depth-of-field",
              "wide-angle", "telephoto", "macro", "panning", "silhouette"}

HIGH_SIGNAL_ADJECTIVES = {
    # Expression
    "serious", "neutral", "calm", "joyful", "happy", "sad", "angry",
    "contemplative", "thoughtful", "confident", "playful", "serene",
    "peaceful", "somber", "moody", "intense", "focused", "distracted",
    "surprised", "shocked", "amused", "delighted", "excited",
    # Lighting
    "bright", "dim", "soft", "harsh", "warm", "cool", "golden", "shadowy",
    "sunny", "overcast", "dramatic", "diffused", "hazy", "misty", "foggy",
    "gloomy", "dark", "vibrant",
    # Color / visual quality
    "colorful", "muted", "pale", "light", "reflective", "glossy", "matte",
    "transparent", "sheer", "blurry", "sharp", "grainy", "noisy", "clear",
    "crisp", "detailed", "textured", "shallow", "intricate", "ornate",
    # Pattern
    "floral", "geometric", "striped", "checkered", "plaid", "polka-dot",
    "patterned", "solid", "printed", "embroidered", "lacy", "laced",
    "knitted", "woven",
    # Style
    "traditional", "modern", "vintage", "classic", "elegant", "casual",
    "formal", "relaxed", "tense", "energetic", "lively", "quiet", "still",
    "dynamic", "static",
    # Material
    "leather", "denim", "cotton", "silk", "satin", "velvet", "wool", "mesh",
    "canvas", "rubber", "metal", "wooden", "stone", "brick", "glass",
    "concrete", "marble",
    # Body / pose
    "open", "closed", "raised", "lowered", "crossed", "folded", "clasped",
    "outstretched", "extended", "bent", "straight", "arched", "tilted",
    "angled", "turned", "twisted",
    # Camera
    "overexposed", "underexposed", "unfocused", "wide", "narrow", "deep",
    "long", "short", "fast", "slow",
}

BURST_DEFAULT_NOUNS = set("""
woman man women men person people group couple child children girl boy adult
figure subject individual participant performer dancer musician singer model
actor actress player athlete student worker volunteer
image photo photograph picture scene background foreground frame camera angle
view perspective shot setting location area space place environment
surrounding atmosphere mood light lighting shadow reflection contrast depth
focus blur bokeh color tone hue texture detail pattern design style look
effect aesthetic
dress shirt pants jacket coat skirt top blouse shoes boots sandals sneakers
heels outfit clothing attire garment fabric material sleeve collar neckline
waist hem pocket button zipper belt strap lace
face head hair eye eyes hand hands arm arms leg legs foot feet body shoulder
shoulders neck back chest hip hips skin expression smile frown gaze nose
mouth lip lips ear ears finger fingers thumb wrist elbow knee ankle
day night morning afternoon evening dusk dawn twilight sunset sunrise summer
winter spring autumn fall
outdoor indoor street park garden building city urban rural beach lake river
ocean forest mountain field stage tent market square plaza sidewalk road path
pathway tree trees grass flower flowers plant plants bench fence wall door
window roof floor ground ceiling stair stairs railing
hanbok korean audience crowd instrument instruments drum drums fan fans
ribbon ribbons headpiece headdress scarf scarves sash patterns
pond stone bridge fountain water gate sky cloud clouds sun sunlight
parade procession ceremony festival event flag flags banner banners float
casket coffin statue cross lantern torch staff
""".split())

VERB_NORMALIZE = {
    "dancing": "dance", "danced": "dance",
    "smiling": "smile", "smiled": "smile",
    "laughing": "laugh", "laughed": "laugh",
    "running": "run", "ran": "run",
    "walking": "walk", "walked": "walk",
    "standing": None, "sitting": None,            # default poses → strip
    "kneeling": "kneel", "knelt": "kneel",
    "leaning": "lean", "leaned": "lean",
    "bending": "bend", "bent": "bend",
    "crouching": "crouch", "crouched": "crouch",
    "bowing": "bow", "bowed": "bow",
    "waving": "wave", "waved": "wave",
    "pointing": "point", "pointed": "point",
    "clapping": "clap", "clapped": "clap",
    "cheering": "cheer", "cheered": "cheer",
    "jumping": "jump", "jumped": "jump",
    "spinning": "spin", "spun": "spin",
    "turning": "turn", "turned": "turn",
    "stretching": "stretch", "stretched": "stretch",
    "kissing": "kiss", "kissed": "kiss",
    "embracing": "embrace", "embraced": "embrace",
    "holding": None, "carrying": None,            # keep the object instead
    "playing": "play", "played": "play",
    "singing": "sing", "sang": "sing",
    "drumming": "drum", "drummed": "drum",
    "performing": None, "performed": None,        # default action
    "posing": "pose", "posed": "pose",
    "praying": "pray", "prayed": "pray",
    "reading": "read", "writing": "write",
    "eating": "eat", "drinking": "drink",
    "wearing": None, "taking": None,
    "raising": "raise", "looking": "looking",     # keep — gaze is signal
}

VERB_BASES = {v for v in VERB_NORMALIZE.values() if v} | {"looking"}

VERB_ING_EXCEPTIONS = {
    "thing", "morning", "evening", "during", "lighting", "clothing",
    "building", "setting", "something", "everything", "nothing", "painting",
    "wedding", "dressing", "heading", "feeling", "meaning", "opening",
    "following", "including", "ceiling", "railing", "string", "ring",
    "king", "spring", "earring", "stocking", "wing",
}

# ═══════════════════════════════════════════════════════════════════════════
# Regex
# ═══════════════════════════════════════════════════════════════════════════

_COLOR_ALT = "red|blue|green|white|black|yellow|purple|pink|orange|brown|gray|grey|gold"
COLOR_PAIR_RE = re.compile(
    rf"\b({_COLOR_ALT})\s+and\s+({_COLOR_ALT})\b", re.IGNORECASE)

DIRECTIONAL_PAIR_RE = re.compile(
    r"\b(low|high|full|upper|half|three-quarter|straight|side|front|back|"
    r"profile|portrait)\s+(angle|view|body|shot|length|on|level)\b",
    re.IGNORECASE)

CAMERA_COMPOUND_RE = re.compile(
    r"\b(close|long)[\s-]+(up|exposure)\b", re.IGNORECASE)

# Fallback hesitancy strip (used when no HesitancyParser pre-pass was applied)
_FALLBACK_HESITANCY = [
    re.compile(r"^a photo[- ]realistic (shoot|photo(graph)?|image)[^.]*?(about|of)\s*", re.I),
    re.compile(r"\b(the )?(image|photo(graph)?|picture) (also )?(shows|captures|features|depicts|is set in)\b", re.I),
    re.compile(r"\bwho (appears|seems) to be\b", re.I),
    re.compile(r"\b(appears|seems) to be\b", re.I),
    re.compile(r"\bcan be seen( in the (distance|background))?\b", re.I),
    re.compile(r"\bin the (middle|center|centre) of the (image|frame|photo)\b", re.I),
    re.compile(r"\bvisible in the (background|foreground|distance)\b", re.I),
    re.compile(r"\bthe overall (mood|aesthetic|atmosphere) is\b", re.I),
    re.compile(r"\bcreating a [a-z ]+ atmosphere\b", re.I),
    re.compile(r"\badding to the [a-z ]+ (ambiance|ambience|atmosphere)\b", re.I),
    re.compile(r"\bexpression on (his|her|their) face\b", re.I),
    re.compile(r"\bthe (image|photo) is taken from\b", re.I),
]

_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9'/-]*", re.IGNORECASE)


# ═══════════════════════════════════════════════════════════════════════════
# Steps
# ═══════════════════════════════════════════════════════════════════════════

def fallback_hesitancy_strip(caption: str) -> str:
    """Light hesitancy pass for when the v4 parser output isn't supplied."""
    text = caption or ""
    for rx in _FALLBACK_HESITANCY:
        text = rx.sub(" ", text)
    return re.sub(r"\s{2,}", " ", text).strip()


def _compound(text: str) -> str:
    text = COLOR_PAIR_RE.sub(lambda m: f"{m.group(1).lower()}/{m.group(2).lower()}", text)
    text = DIRECTIONAL_PAIR_RE.sub(lambda m: f"{m.group(1).lower()}-{m.group(2).lower()}", text)
    text = CAMERA_COMPOUND_RE.sub(lambda m: f"{m.group(1).lower()}-{m.group(2).lower()}", text)
    # gaze compounds
    text = re.sub(r"\blooking (directly )?at (the )?camera\b", "looking-at-camera", text, flags=re.I)
    text = re.sub(r"\blooking away\b", "looking-away", text, flags=re.I)
    text = re.sub(r"\blooking at each other\b", "looking-at-each-other", text, flags=re.I)
    text = re.sub(r"\bhand(s)? on (her |his |their )?hip(s)?\b", "hand-on-hip", text, flags=re.I)
    text = re.sub(r"\bhand(s)? in (her |his |their )?pocket(s)?\b", "hands-in-pockets", text, flags=re.I)
    text = re.sub(r"\barms? crossed\b", "arms-crossed", text, flags=re.I)
    text = re.sub(r"\barms? (raised|outstretched)\b", lambda m: f"arms-{m.group(1).lower()}", text, flags=re.I)
    text = re.sub(r"\beyes? closed\b", "eyes-closed", text, flags=re.I)
    text = re.sub(r"\blying down\b", "lying-down", text, flags=re.I)
    return text


def _normalize_verb(tok: str) -> Optional[str]:
    """Return normalized token, None to drop, or tok unchanged."""
    if tok in VERB_NORMALIZE:
        return VERB_NORMALIZE[tok]
    if tok.endswith("ing") and len(tok) > 5 and tok not in VERB_ING_EXCEPTIONS \
            and "-" not in tok and "/" not in tok:
        stem = tok[:-3]
        if len(stem) > 2 and stem[-1] == stem[-2]:       # drumming → drum
            stem = stem[:-1]
        elif stem and stem[-1] in "cdgklmprstuvz":       # dancing → dance
            stem = stem + "e"
        return stem
    return tok


def tokenize(text: str) -> List[str]:
    text = _compound(text.lower())
    out = []
    for tok in _TOKEN_RE.findall(text):
        tok = tok.strip("'-")
        if not tok or tok in STOP_WORDS:
            continue
        norm = _normalize_verb(tok)
        if norm is None:
            continue
        out.append(norm)
    return out


def _is_verb(t: str) -> bool:
    return t in VERB_BASES


def _is_proper_noun(t: str, raw_caption: str) -> bool:
    # Capitalized mid-sentence in the original text → proper noun.
    return bool(re.search(rf"(?<![.!?]\s)(?<!^)\b{re.escape(t.capitalize())}\b",
                          raw_caption or ""))


# ═══════════════════════════════════════════════════════════════════════════
# Main entry
# ═══════════════════════════════════════════════════════════════════════════

def burst_keywords(captions: List[str], selected_idx: int,
                   pre_stripped: bool = True) -> str:
    """
    captions:      1–26 Florence captions from one burst (the selected frame's
                   caption included). Pass hesitancy-cleaned text when you have
                   it (pre_stripped=True); raw Florence text otherwise.
    selected_idx:  index of the target image's caption.
    returns:       "12-16 space-separated keywords" (lowercase).
    """
    if not captions or not (0 <= selected_idx < len(captions)):
        return ""

    stripped = [c if pre_stripped else fallback_hesitancy_strip(c)
                for c in captions]
    stripped = [fallback_hesitancy_strip(s) for s in stripped]  # idempotent

    token_lists = [tokenize(s) for s in stripped]
    burst_size = len(captions)

    # Burst frequency table (presence per caption)
    burst_freq: dict = defaultdict(int)
    for toks in token_lists:
        for t in set(toks):
            burst_freq[t] += 1

    selected_tokens = token_lists[selected_idx]
    if not selected_tokens:
        return ""
    selected_freq = Counter(selected_tokens)
    selected_total = len(selected_tokens)
    raw_selected = captions[selected_idx]

    all_identical = burst_size > 1 and all(
        set(tl) == set(selected_tokens) for tl in token_lists)

    scored = []
    for token, s_count in selected_freq.items():
        b_count = burst_freq.get(token, 0)
        s_f = s_count / max(selected_total, 1)
        rarity = math.log(burst_size / max(1 + b_count, 1)) if burst_size > 1 else 1.0
        if burst_size > 20:
            rarity = max(rarity, 0.1)          # floor — prevent total collapse
        weight = s_f * max(rarity, 0.0)

        if _is_verb(token):                     weight *= 2.0
        if token in COLORS or "/" in token:     weight *= 1.5
        if token in DIRECTIONAL:                weight *= 1.5
        if _is_proper_noun(token, raw_selected): weight *= 2.0
        if token in TECH_PHOTO:                 weight *= 1.5
        if token in ("not", "without"):         weight *= 2.0
        if token in BURST_DEFAULT_NOUNS:        weight *= 0.3
        if token in GENERIC_ADJ:                weight *= 0.5
        if token in AGE_WORDS:                  weight *= 0.2
        if token in HEDGE_RESIDUE:              weight *= 0.1
        if token in NUMBER_WORDS or token.isdigit(): weight *= 0.3
        if token in SKIN_WORDS:                 weight *= 0.3

        scored.append((weight, token))

    # Fallback ordering for degenerate bursts: verb → adj → everything else
    if burst_size == 1 or all_identical or all(w <= 0 for w, _ in scored):
        def prio(t):
            if _is_verb(t):
                return 0
            if t in HIGH_SIGNAL_ADJECTIVES:
                return 1
            if t not in BURST_DEFAULT_NOUNS:
                return 2
            return 3
        ordered = sorted(selected_freq, key=lambda t: (prio(t), -selected_freq[t]))
        return " ".join(ordered[:16])

    # No surviving verbs → boost top adjectives
    if not any(_is_verb(t) for w, t in scored if w > 0):
        scored = [(w * 2.0 if t in HIGH_SIGNAL_ADJECTIVES else w, t)
                  for w, t in scored]

    scored.sort(key=lambda x: (-x[0], x[1]))

    # 1. Guarantee top 3 by weight
    selected = [t for _, t in scored[:3]]

    # 2. Fill with best non-defaults
    for w, t in scored[3:]:
        if len(selected) >= 16:
            break
        if t in selected:
            continue
        if t in BURST_DEFAULT_NOUNS and burst_freq[t] >= burst_size * 0.7:
            continue
        if w <= 0:
            continue
        selected.append(t)

    # 3. Relax: allow burst-common in <30% of burst
    if len(selected) < 12:
        threshold = burst_size * 0.3
        for w, t in scored:
            if len(selected) >= 12:
                break
            if t not in selected and (burst_freq[t] <= threshold or w > 0):
                selected.append(t)

    # 4. Pad with anything remaining
    if len(selected) < 12:
        for w, t in scored:
            if len(selected) >= 12:
                break
            if t not in selected:
                selected.append(t)

    return " ".join(selected[:16])


# ═══════════════════════════════════════════════════════════════════════════
# Self-test (design-doc Korean dance burst)
# ═══════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    burst = [
        "A group of three women in red and white hanbok playing traditional "
        "Korean drums on a stage under a white tent. the woman in the center "
        "has a serious expression and is looking directly at the camera. "
        "the lighting is dim with a purple spotlight.",
        "A group of three women in red and white hanbok performing a "
        "traditional Korean dance on a stage under a white tent. all three "
        "women are smiling and looking at each other.",
        "A group of three women in red and white hanbok playing traditional "
        "Korean instruments on a stage under a white tent. the woman on the "
        "left is focused on her instrument.",
        "A group of three women in red and white hanbok performing a "
        "traditional Korean dance on a stage under a white tent. the woman "
        "on the right is spinning with her arms outstretched.",
        "A group of three women in red and white hanbok bowing to the "
        "audience on a stage under a white tent. the woman in the center is "
        "holding a bow.",
    ]
    for i in range(len(burst)):
        print(f"frame {i}: {burst_keywords(burst, i, pre_stripped=False)}")
