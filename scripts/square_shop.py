"""Pull the published products of the parish Square Online store into _data/shop.json.

Uses the store's public storefront API (no keys). Keeps the manual settings
(show, intro, store_url) and any hand-edited Russian/English names or notes
for products that are still in Square (matched by square_id).
"""
import html, io, json, os, re, sys, urllib.request

USER, SITE = "153971870", "900513055530914184"
STORE = "https://shop.russianchurchvb.org/"
API = (f"https://cdn5.editmysite.com/app/store/api/v28/editor/users/{USER}/sites/{SITE}/products"
       "?page={page}&per_page=100&include=images&visibilities[]=visible")
PATH = "_data/shop.json"
# Photos are copied to the site (lali 2026-12-09): some phones failed to load them from Square's CDN.
IMG_DIR = "img/shop"
IMG_MAX = 900  # px, longest side; cards are ~300 px wide, the zoom view gets the rest
COLORS_RU = {"anthracite": "антрацитовая", "deep teal": "тёмно-бирюзовая", "green bay": "серо-зелёная",
             "kaffa coffee": "кофейная", "misty grey": "светло-серая", "blue grey": "серо-голубая", "blush": "пудровая"}
# Tees of one design in several colours are shown on the site as one card with colour swatches.
SWATCH = {"anthracite": "#4b4746", "deep teal": "#58718a", "green bay": "#7d9a8f", "kaffa coffee": "#9c766c"}
COVER = {"A Saint Is A Sinner": "anthracite", "Building Here Remembered There": "deep teal",
         "Higgs Boson To Love?": "green bay", "Sin Builds Walls We Build A Church": "kaffa coffee"}

PRINTS = {"Churches": ("churches", "Церкви", "Churches", "hoodie"),
          "Angels": ("angels", "Ангелы", "Angels", "hoodie"),
          "Reindeer and Trees": ("reindeer", "Олени и ёлки", "Reindeer and Trees", "hoodie")}
TYPES = {"hoodie": ("Худи", "Hoodie"), "sweatshirt": ("Свитшот", "Sweatshirt"),
         "tee": ("Футболка", "T-shirt"), "dress": ("Платье", "Dress")}
TYPE_ORDER = ["hoodie", "sweatshirt", "tee", "dress"]

def print_grouping(it):
    """All-over print items (white fabric) are grouped by print; the variants are item types."""
    m = re.search(r'"(Churches|Angels|Reindeer and Trees)"', it["name_en"])
    if not m:
        return None
    key, ru, en, cover = PRINTS[m.group(1)]
    n = it["name_en"].lower()
    t = "dress" if "dress" in n else "hoodie" if "hoodie" in n else "sweatshirt" if "sweatshirt" in n else "tee"
    return {"group": "print-" + key, "group_title_ru": f"Принт «{ru}»", "group_title_en": f"Print “{en}”",
            "color_ru": TYPES[t][0], "color_en": TYPES[t][1], "swatch": "", "chip": True,
            "order": TYPE_ORDER.index(t), "cover": t == cover}

# lali 2026-11-29: yellow bodysuit, blue toddler tee, pink sweatshirt, orange hoodie
KIDS = {"baby": ("Боди", "Baby bodysuit", 0), "toddler": ("Футболка", "Toddler tee", 1),
        "sweatshirt": ("Свитшот", "Kids sweatshirt", 2), "hoodie": ("Худи", "Kids hoodie", 3)}

def kids_grouping(it):
    """Children's items: one card «Детское» with a chip per item."""
    n = it["name_en"].lower()
    if not re.search(r"toddler|baby|kids", n):
        return None
    k = "toddler" if "toddler" in n else "baby" if "baby" in n else "hoodie" if "hoodie" in n else "sweatshirt"
    ru, en, order = KIDS[k]
    return {"group": "kids", "group_title_ru": "Детское", "group_title_en": "Kids",
            "color_ru": ru, "color_en": en, "swatch": "", "chip": True, "order": order, "cover": k == "hoodie"}

# Site order: hoodies, tees with inscriptions, prints, kids, headwear
PRINT_RANK = {"print-churches": 0, "print-angels": 1, "print-reindeer": 2}
def rank(it):
    """Rows: 0 embroidered hoodies, 1 inscription tees, 2-4 prints, 9 kids, 10 headwear; anything unrecognised
    goes after the prints, so a renamed product can never jump to the top row."""
    g = it["group"]
    if g in PRINT_RANK: return 2 + PRINT_RANK[g]
    if g == "kids": return 9
    if g.startswith("hat-") or re.search(r"(?i)\b(hat|beanie|cap)\b", it["name_en"]): return 10  # headwear: last row, each separate
    if g: return 1
    if re.search(r"(?i)hoodie", it["name_en"]): return 0
    return 8

# Headwear: one card per hat with a colour swatch per listing (Printful names them "Dad hat, Navy").
HAT_GROUPS = {
    "dad hat": ("hat-dad", "Кепка Dad hat", "Dad hat", "white", "navy", ["navy", "red", "pink", "light blue", "white"]),
    "pom-pom beanie": ("hat-pompom", "Шапка с помпоном", "Pom-Pom Beanie", "grey", "navy",
                       ["navy", "burgundy", "pink", "grey", "gold"]),
    "rib knit beanie 2.0": ("hat-rib", "Шапка-бини в рубчик", "Rib Knit Beanie 2.0", "light blue", "navy",
                            ["red", "dark teal", "blue", "gold", "navy", "light blue"]),
    "vintage cotton twill cap": ("hat-vintage", "Кепка из хлопка винтаж", "Vintage Cotton Twill Cap", "red", "red",
                                 ["red", "navy", "burgundy", "grey"]),
}
HAT_SWATCH = {"navy": "#1f2a44", "red": "#b01c30", "pink": "#ee7fa6", "light blue": "#b2cce0", "white": "#ffffff",
              "burgundy": "#a8283a", "grey": "#807f7f", "gold": "#f0a21d", "dark teal": "#3d5f66", "blue": "#4a77c0"}
HAT_RU = {"black": "чёрный", "navy": "тёмно-синий", "red": "красный", "pink": "розовый", "light blue": "голубой", "white": "белый",
          "burgundy": "бордовый", "grey": "серый", "gold": "золотистый", "dark teal": "тёмно-бирюзовый", "blue": "синий"}

def hat_grouping(it):
    m = re.match(r"(?i)(dad hat|pom-pom beanie|rib knit beanie 2\.0|vintage cotton twill cap)(?: army)?(?:,\s*(.+))?$", it["name_en"].strip())
    if not m:
        return None
    key = m.group(1).lower()
    g, ru, en, default, cover, order = HAT_GROUPS[key]
    c = (m.group(2) or default).strip().lower()
    return {"group": g, "group_title_ru": ru, "group_title_en": en, "color_en": c.title(),
            "color_ru": HAT_RU.get(c, c), "swatch": HAT_SWATCH.get(c, "#999"),
            "order": order.index(c) if c in order else 99, "cover": c == cover}

# ---- Optina by the Sea names (lali 2026-12-02). Square names are English; these build the Russian ones
# and the site groups. Older Square names still fall through to the rules below.
LINE_HOODIE = {"incense": "Ладан", "atlantic morning": "Атлантика", "matins": "Утреня", "optina mist": "Оптинский туман"}
LINE_TEES = {"The Way": "Путь", "Remember Me": "Помяни мя", "The God Particle": "Частица", "Walls": "Стены"}
LINE_TEE_COVER = {"The Way": "anthracite", "Remember Me": "deep teal", "The God Particle": "green bay", "Walls": "kaffa coffee"}
LINE_PRINTS = {"City on a Hill": ("churches", "Град на горе", "hoodie"),
               "Guardians": ("angels", "Хранители", "hoodie"),
               "Nativity in the New World": ("reindeer", "Рождество въ Новомъ Свѣтѣ", "hoodie")}
LINE_PRINT_TYPES = {"hoodie": "hoodie", "sweatshirt": "sweatshirt", "t-shirt": "tee", "dress": "dress"}
LINE_KIDS = {"bodysuit": "baby", "toddler tee": "toddler", "sweatshirt": "sweatshirt", "hoodie": "hoodie"}
# lali 2026-12-02 (later): names in quotes; Vintage cap = Abba, Dad hat = Heavenly Host
LINE_HATS = {"abba cap": ("vintage cotton twill cap", "Кепка «Авва»", "“Abba” Cap"),
             "lampada beanie": ("rib knit beanie 2.0", "Шапка «Лампада»", "“Lampada” Beanie"),
             "lighthouse pom-pom beanie": ("pom-pom beanie", "Шапка с помпоном «Маяк»", "“Lighthouse” Pom-Pom Beanie"),
             "heavenly host dad hat": ("dad hat", "Кепка «Небесное воинство»", "“Heavenly Host” Dad Hat")}
QUOTES = r'["\u201c\u201d\u00ab\u00bb\u201e]'

def line_item(en):
    """New-style Square name -> dict with name_ru and grouping fields, or None."""
    en = re.sub(r"\s+", " ", re.sub(QUOTES, "", en)).strip()
    m = re.match(r"(?i)quiet light hoodie,\s*(.+)$", en)
    if m:
        c = m.group(1).strip()
        return {"name_ru": f"Худи «Свете тихий», «{LINE_HOODIE.get(c.lower(), c)}»",
                "group": "", "color_en": "", "color_ru": "", "swatch": "", "cover": False,
                "order": list(LINE_HOODIE).index(c.lower()) if c.lower() in LINE_HOODIE else 99}
    m = re.match(r"(.+?) T-shirt,\s*(.+)$", en)
    if m and m.group(1) in LINE_TEES:
        g, c = m.group(1), m.group(2).strip()
        cru = COLORS_RU.get(c.lower(), c.lower())
        return {"name_ru": f"Футболка «{LINE_TEES[g]}», {cru}", "group": g,
                "group_title_ru": f"Футболка «{LINE_TEES[g]}»", "group_title_en": f"“{g}” T-shirt",
                "color_en": c, "color_ru": cru, "swatch": SWATCH.get(c.lower(), "#999"),
                "cover": LINE_TEE_COVER[g] == c.lower()}
    m = re.match(r"(.+?) (Hoodie|Sweatshirt|T-shirt|Dress)$", en, re.I)
    if m and m.group(1) in LINE_PRINTS:
        key, ru, cover = LINE_PRINTS[m.group(1)]
        t = LINE_PRINT_TYPES[m.group(2).lower()]
        return {"name_ru": f"{TYPES[t][0]} «{ru}»", "group": "print-" + key, "group_title_ru": f"«{ru}»",
                "group_title_en": f"“{m.group(1)}”", "color_ru": TYPES[t][0], "color_en": TYPES[t][1], "swatch": "",
                "chip": True, "order": TYPE_ORDER.index(t), "cover": t == cover}
    m = re.match(r"(?i)little flock (bodysuit|toddler tee|sweatshirt|hoodie)$", en)
    if m:
        k = LINE_KIDS[m.group(1).lower()]
        ru, cen, order = KIDS[k]
        return {"name_ru": f"«Малое стадо», {ru.lower()}", "group": "kids", "group_title_ru": "«Малое стадо»",
                "group_title_en": "“Little Flock”", "color_ru": ru, "color_en": cen, "swatch": "", "chip": True,
                "order": order, "cover": k == "hoodie"}
    m = re.match(r"(?i)(abba cap|lampada beanie|lighthouse pom-pom beanie|heavenly host dad hat)(?:,\s*(.+))?$", en)
    if m:
        old_key, ru, title_en = LINE_HATS[m.group(1).lower()]
        g, _, _, default, cover, order = HAT_GROUPS[old_key]
        c = (m.group(2) or default).strip().lower()
        return {"name_ru": ru, "group": g, "group_title_ru": ru, "group_title_en": title_en,
                "color_en": c.title(), "color_ru": HAT_RU.get(c, c), "swatch": HAT_SWATCH.get(c, "#999"),
                "order": order.index(c) if c in order else 99, "cover": c == cover}
    return None

def grouping(it):
    """T-shirt “Text”, Colour -> group/colour fields (empty for single items)."""
    li = line_item(it["name_en"])
    if li:
        li = dict(li); li.pop("name_ru")
        return li
    kg = kids_grouping(it)
    if kg:
        return kg
    hg = hat_grouping(it)
    if hg:
        return hg
    pg = print_grouping(it)
    if pg:
        return pg
    m = re.match(r"T-shirt “(.+)”, (.+)$", it["name_en"])
    if not m:
        return {"group": "", "color_en": "", "color_ru": "", "swatch": "", "cover": False}
    g, c = m.group(1), m.group(2)
    return {"group": g, "color_en": c, "color_ru": COLORS_RU.get(c.lower(), c.lower()),
            "swatch": SWATCH.get(c.lower(), "#999"), "cover": COVER.get(g, "") == c.lower()}

HATS = [(r"dad hat", "Кепка Dad hat"), (r"pom-pom beanie", "Шапка с помпоном"),
        (r"rib knit beanie", "Шапка-бини в рубчик"), (r"vintage cotton twill cap", "Кепка из хлопка винтаж")]

KEEP = ("name_ru", "name_en", "kind", "note_ru", "note_en")

def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (parish website updater)", "Accept": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=30))

def names(sq):
    """Square name -> (ru, en). 'T-Shirt "Text"' becomes 'Футболка «Text»'."""
    sq = re.sub(r"\s+", " ", html.unescape(sq)).strip()
    li = line_item(sq)
    if li:
        return li["name_ru"], sq
    # Quotes in Square names come and go (straight, curly, «», or none at all), so drop them all and
    # put plain quotes back around the known inscription / print name. Lookarounds instead of \b,
    # because inscriptions may end in punctuation ("Higgs Boson To Love?").
    sq = re.sub(r"\s+", " ", re.sub(r'["\u201c\u201d\u00ab\u00bb\u201e]', "", sq)).strip()
    for k in list(COVER) + ["Reindeer and Trees", "Churches", "Angels"]:
        pat = rf"(?<!\w){re.escape(k)}(?!\w)"
        if re.search(pat, sq, re.I):
            sq = re.sub(pat, f'"{k}"', sq, count=1, flags=re.I)
            break
    m = re.search(r'"([^"]+)"', sq)
    for pat, ru in HATS:
        if re.search(pat, sq, re.I):
            return ru, sq
    if m and re.search(r"(?i)toddler|baby|kids", sq):
        return sq, sq
    if m and re.search(r"(?i)dress|hoodie|sweatshirt|all-over|men.s", sq):
        # patterned items: keep the English name, build a Russian one by item type
        pat = m.group(1)
        ru_pat = {"Churches": "Церкви", "Angels": "Ангелы", "Reindeer and Trees": "Олени и ёлки"}.get(pat, pat)
        if re.search(r"(?i)dress", sq): kind = "Платье-футболка"
        elif re.search(r"(?i)hoodie", sq): kind = "Худи"
        elif re.search(r"(?i)sweatshirt", sq): kind = "Свитшот"
        else: kind = "Мужская футболка"
        return f"{kind} «{ru_pat}»", sq
    if re.search(r"t-?shirt", sq, re.I) and m:
        color = sq[m.end():].strip(" ,-–")
        if color:
            return (f"Футболка «{m.group(1)}», {COLORS_RU.get(color.lower(), color.lower())}",
                    f"T-shirt “{m.group(1)}”, {color}")
        return f"Футболка «{m.group(1)}»", f"T-shirt “{m.group(1)}”"
    if re.search(r"t-?shirt", sq, re.I):
        model = re.sub(r"(?i)unisex|organic|cotton|t-?shirt", "", sq)
        model = re.sub(r"\s+", " ", model).strip()
        return f"Футболка {model}".strip(), f"T-shirt {model}".strip()
    return sq, sq

def fetch_bytes(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (parish website updater)"})
    return urllib.request.urlopen(req, timeout=60).read()

def shrink(data):
    """JPEG bytes at most IMG_MAX px on the longest side -> (bytes, width, height)."""
    from PIL import Image, ImageOps
    im = ImageOps.exif_transpose(Image.open(io.BytesIO(data)))
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = Image.new("RGB", im.size, (255, 255, 255))
        bg.paste(im, mask=im.split()[-1])
        im = bg
    im = im.convert("RGB")
    im.thumbnail((IMG_MAX, IMG_MAX), Image.LANCZOS)
    out = io.BytesIO()
    im.save(out, "JPEG", quality=82, optimize=True, progressive=True)
    return out.getvalue(), im.width, im.height

def img_size(path):
    from PIL import Image
    with Image.open(path) as im:
        return im.width, im.height

def localize(it, prev):
    """Point it["image"] at a copy in img/shop/. The file is named after Square's upload id, so a new or
    changed photo gets a new file and an unchanged one is not downloaded again. If Square can't be reached,
    the previous copy (or, failing that, Square's own URL) is used."""
    url = it.get("image") or ""
    if not url.startswith("http"):
        return
    stem = re.sub(r"[^A-Za-z0-9_-]", "", os.path.splitext(url.split("?")[0].rsplit("/", 1)[-1])[0])
    if not stem:
        return
    path = f"{IMG_DIR}/{stem}.jpg"
    try:
        if os.path.exists(path):
            w, h = img_size(path)
        else:
            data, w, h = shrink(fetch_bytes(url))
            os.makedirs(IMG_DIR, exist_ok=True)
            with open(path, "wb") as f:
                f.write(data)
            print("photo saved:", path, f"{w}x{h}", f"{len(data) // 1024} KB")
    except Exception as e:
        print("photo not copied, item", it["square_id"], ":", e)
        p = (prev or {}).get("image", "")
        if p.startswith("/") and os.path.exists(p.lstrip("/")):
            it.update(image=p, image_w=prev.get("image_w"), image_h=prev.get("image_h"))
        return
    it.update(image="/" + path, image_w=w, image_h=h)

def num(x):
    x = round(float(x), 2)
    return int(x) if x == int(x) else f"{x:.2f}"

products, page = [], 1
try:
    while True:
        d = get(API.format(page=page))
        products += d.get("data") or []
        pg = (d.get("meta") or {}).get("pagination") or {}
        if page >= pg.get("total_pages", 1):
            break
        page += 1
except Exception as e:
    print("Square fetch failed, shop left as is:", e)
    sys.exit(0)

def noq(x):  # no quotation marks anywhere in the shop (lali, 2026-11-28)
    return re.sub(r"\s+", " ", re.sub(r'["\u201c\u201d\u00ab\u00bb]', "", x or "")).strip()

shop = json.load(open(PATH, encoding="utf-8"))
old = {it.get("square_id"): it for it in shop.get("items", []) if it.get("square_id")}
items = []
for p in products:
    if p.get("visibility") != "visible":
        continue
    ru, en = names(p.get("name", ""))
    price = p.get("price") or {}
    imgs = (p.get("images") or {}).get("data") or []
    it = {
        "square_id": p["id"],
        "image": imgs[0].get("absolute_url", "") if imgs else "",
        "name_ru": ru, "name_en": en,
        "price": num(price["low"]) if price.get("low") is not None else "",
        "price_from": bool(price.get("high")) and price.get("high") != price.get("low"),
        "kind": "merch",
        "link": STORE + p["site_link"] if p.get("site_link") else (p.get("absolute_site_link") or STORE),
        "note_ru": "", "note_en": "",
        "sold_out": bool((p.get("badges") or {}).get("out_of_stock")),
    }
    localize(it, old.get(p["id"]))
    it.update(grouping(it))  # group from the Square name, before any hand edits in Pages CMS
    it["square_name"] = en
    prev = old.get(p["id"])
    if prev and prev.get("square_name", "") != en and (prev.get("square_name") or line_item(en)):
        # renamed in Square: the new Square name wins over older (hand or auto) names
        prev = {k: v for k, v in prev.items() if k not in ("name_ru", "name_en")}
    if prev:  # keep what was edited by hand in Pages CMS
        for k in KEEP:
            if prev.get(k):
                if k in ("name_ru", "name_en") and noq(prev[k]) == noq(it[k]):
                    continue  # unchanged by hand: keep the auto name (grouping needs the quotes)
                it[k] = prev[k]
    items.append(it)

for it in items:
    it["tail"] = rank(it) == 10  # headwear: rendered after all groups, whatever the grouping order
    if line_item(it["name_en"]):
        continue  # new line names keep their quotes (lali 2026-12-02)
    for k in ("name_ru", "name_en", "group_title_ru", "group_title_en"):
        if k in it:
            it[k] = noq(it[k])
# Headwear rows (lali 2026-11-29): vintage caps, rib knit, pom-pom, dad hats
HAT_ROW = {"hat-vintage": "0", "hat-rib": "1", "hat-pompom": "2", "hat-dad": "3"}
# Tee rows keep the old order: Saint (The Way), Building (Remember Me), Higgs (The God Particle), Walls
HAT_ROW.update({g: "!" + str(n) for n, g in enumerate(LINE_TEES)})
items.sort(key=lambda it: (rank(it), HAT_ROW.get(it["group"], it["group"]), it.get("order", 0), it["name_en"].lower()))
shop["items"] = items
# Drop copies of photos no product uses any more.
used = {it["image"].lstrip("/") for it in items if it.get("image", "").startswith("/")}
if os.path.isdir(IMG_DIR):
    for fn in os.listdir(IMG_DIR):
        if fn.endswith(".jpg") and f"{IMG_DIR}/{fn}" not in used:
            os.remove(f"{IMG_DIR}/{fn}")
            print("photo removed:", fn)
with open(PATH, "w", encoding="utf-8") as f:
    json.dump(shop, f, ensure_ascii=False, indent=2)
    f.write("\n")
print(f"{len(items)} products from Square")
