"""Central app appearance: one saved theme (settings key 'theme') -> one generated stylesheet served at /app.css.

The saved theme only holds *inputs* (colours, font, size, radius, density, sidebar, mode). All derived colours are computed
in CSS with color-mix(), so the Appearance page's live preview and the real pages use exactly the same rules."""
import hashlib
import json
import re

HEX = re.compile(r"^#[0-9a-fA-F]{6}$")

FONTS = {   # key: (label, css stack, note)
    "manrope": ("Manrope", 'Manrope,Inter,system-ui,"Segoe UI",Roboto,sans-serif', "Uses Manrope if installed on the computer, otherwise Inter"),
    "inter": ("Inter", 'Inter,system-ui,"Segoe UI",Roboto,sans-serif', "Built in"),
    "poppins": ("Poppins", 'Poppins,Inter,system-ui,"Segoe UI",sans-serif', "Built in"),
    "aptos": ("Aptos Narrow", '"Aptos Narrow",Aptos,"Arial Narrow",system-ui,"Segoe UI",sans-serif', "Needs Microsoft 365 / Windows font on each computer"),
    "century": ("Century Gothic", '"Century Gothic",CenturyGothic,AppleGothic,Inter,system-ui,sans-serif', "Needs the Windows font on each computer"),
    "impact": ("Impact", 'Impact,"Arial Narrow Bold",Haettenschweiler,sans-serif', "Needs the Windows font on each computer"),
    "system": ("System default", 'system-ui,"Segoe UI",Roboto,Helvetica,Arial,sans-serif', "The computer's own UI font"),
}
SIZES = {"small": 0.93, "medium": 1.0, "large": 1.1}
RADII = {"sharp": 0.25, "medium": 1.0, "round": 1.6}
DENSITIES = ("comfortable", "compact")
SIDEBARS = ("light", "dark", "brand")
MODES = ("light", "dark", "auto")
KEYS = ("bg", "card", "ink", "mute", "line")

_L = lambda bg, card, ink, mute, line: dict(bg=bg, card=card, ink=ink, mute=mute, line=line)
PRESETS = {
    "classic": {"label": "Classic Red", "note": "The current XcelArts look", "brand": "#E53945", "sidebar": "light", "mode": "light",
                "light": _L("#F5F6FA", "#FFFFFF", "#182230", "#667085", "#E5E9F0"),
                "dark": _L("#12171D", "#1B222B", "#E6EBF1", "#98A4B3", "#2B3542")},
    "ocean": {"label": "Ocean Blue", "note": "Cool and clean", "brand": "#1F7FB8", "sidebar": "dark", "mode": "light",
              "light": _L("#F1F6FB", "#FFFFFF", "#13283D", "#5B7288", "#DAE5EF"),
              "dark": _L("#0F1A24", "#17232F", "#E4EEF7", "#93A8BC", "#27384A")},
    "forest": {"label": "Forest Green", "note": "Calm and natural", "brand": "#15803D", "sidebar": "light", "mode": "light",
               "light": _L("#F3F8F4", "#FFFFFF", "#14291F", "#5A7064", "#DAE7DE"),
               "dark": _L("#101A15", "#18241D", "#E3F0E7", "#92A99A", "#26382D")},
    "sand": {"label": "Warm Sand", "note": "Soft and warm", "brand": "#C2610C", "sidebar": "light", "mode": "light",
             "light": _L("#FAF6F0", "#FFFFFF", "#2B2118", "#7A6A5A", "#EADFD0"),
             "dark": _L("#1A1510", "#241E17", "#F2EADF", "#B1A18E", "#3A3023")},
    "slate": {"label": "Slate Dark", "note": "Dark mode, easy on the eyes", "brand": "#E5484D", "sidebar": "dark", "mode": "dark",
              "light": _L("#F4F5F7", "#FFFFFF", "#1A2027", "#667085", "#E1E5EA"),
              "dark": _L("#0E1217", "#171C23", "#E8ECF1", "#9AA5B4", "#262E38")},
}
DEFAULT_KEY = "classic"


def default_theme():
    p = PRESETS[DEFAULT_KEY]
    return {"preset": DEFAULT_KEY, "mode": p["mode"], "brand": p["brand"], "sidebar": p["sidebar"], "font": "manrope", "size": "medium",
            "radius": "medium", "density": "comfortable", "light": dict(p["light"]), "dark": dict(p["dark"])}


def clean(raw):
    """Validate anything coming from the form or the database; anything invalid falls back to the default."""
    d = default_theme()
    if not isinstance(raw, dict):
        return d
    def pick(v, ok, fallback):
        return v if v in ok else fallback
    d["preset"] = pick(raw.get("preset"), list(PRESETS) + ["custom"], "custom")
    d["mode"] = pick(raw.get("mode"), MODES, d["mode"])
    d["sidebar"] = pick(raw.get("sidebar"), SIDEBARS, d["sidebar"])
    d["font"] = pick(raw.get("font"), list(FONTS), d["font"])
    d["size"] = pick(raw.get("size"), list(SIZES), d["size"])
    d["radius"] = pick(raw.get("radius"), list(RADII), d["radius"])
    d["density"] = pick(raw.get("density"), DENSITIES, d["density"])
    b = raw.get("brand")
    if isinstance(b, str) and HEX.match(b):
        d["brand"] = b.upper()
    for mode in ("light", "dark"):
        src = raw.get(mode) if isinstance(raw.get(mode), dict) else {}
        for k in KEYS:
            v = src.get(k)
            if isinstance(v, str) and HEX.match(v):
                d[mode][k] = v.upper()
    return d


def load(conn):
    row = conn.execute("SELECT value FROM settings WHERE key='theme'").fetchone()
    if not row:
        return default_theme()
    try:
        return clean(json.loads(row["value"]))
    except ValueError:
        return default_theme()


def save(conn, theme):
    conn.execute("INSERT INTO settings(key,value) VALUES('theme',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (json.dumps(clean(theme), sort_keys=True),))


def reset(conn):
    conn.execute("DELETE FROM settings WHERE key='theme'")


def version(theme, css_stamp):
    return hashlib.md5((json.dumps(theme, sort_keys=True) + str(css_stamp)).encode()).hexdigest()[:10]


def _inputs(theme, mode):
    p = theme[mode]
    brand = theme["brand"]
    if mode == "dark":
        brand = "color-mix(in srgb,%s 86%%,#fff)" % brand
    return "--t-bg:%s;--t-card:%s;--t-ink:%s;--t-mute:%s;--t-line:%s;--t-brand:%s;" % (p["bg"], p["card"], p["ink"], p["mute"], p["line"], brand)


# Derived tokens: the same block styles the real pages (:root, .pg, .dash, .sk) and the preview box (.apv).
DERIVED = """
:root,.pg,.dash,.sk,.apv{
  --bg:var(--t-bg);--bg2:var(--t-bg);--card:var(--t-card);--card2:var(--t-card);--ink:var(--t-ink);--ink2:var(--t-ink);
  --mute:var(--t-mute);--mute2:var(--t-mute);--line:var(--t-line);--line2:var(--t-line);
  --brand:var(--t-brand);--brand2:color-mix(in srgb,var(--t-brand) 82%,#000);
  --red:var(--t-brand);--red-ink:color-mix(in srgb,var(--t-brand) 78%,#000);
  --red-soft:color-mix(in srgb,var(--t-brand) 11%,var(--t-card));--red-bg:var(--red-soft);
  --surf2:color-mix(in srgb,var(--t-card) 95%,var(--t-ink));--surf3:color-mix(in srgb,var(--t-card) 90%,var(--t-ink));
  --ink3:color-mix(in srgb,var(--t-ink) 70%,var(--t-mute));
  --ff:var(--t-ff);
}
body,body:has(.pg),body:has(.dash),body:has(.sk){background:var(--t-bg);color:var(--t-ink)}
"""
SB = {
    "light": "--sb-bg:var(--surf2);--sb-line:var(--t-line);--sb-text:var(--ink3);--sb-mute:var(--t-mute);--sb-ink:var(--t-ink);--sb-hover:var(--surf3);",
    "dark": "--sb-bg:#0F172A;--sb-line:#1E293B;--sb-text:#CBD5E1;--sb-mute:#94A3B8;--sb-ink:#fff;--sb-hover:#1E293B;",
    "brand": "--sb-bg:var(--t-brand);--sb-line:rgba(255,255,255,.22);--sb-text:#fff;--sb-mute:rgba(255,255,255,.78);--sb-ink:#fff;--sb-hover:rgba(255,255,255,.14);",
}
SB_ACTIVE = {   # the sidebar's active item uses --red*, so give it contrast on dark/brand sidebars
    "light": "",
    "dark": "{s} nav a[aria-current=page]{{--red:#fff;--red-ink:#fff;--red-bg:rgba(255,255,255,.12)}}",
    "brand": "{s} nav a[aria-current=page]{{--red:#fff;--red-ink:#fff;--red-bg:rgba(255,255,255,.2)}}",
}

DENSITY_CSS = """
.sk td,.sk th,.otbl td,.otbl th,.odt td,.odt th,.tt td,.tt th,.cs-t td,.cs-t th,.rt td,.rt th{padding-top:5px!important;padding-bottom:5px!important}
.cs-t td,.cs-t th{height:34px!important}.tt th{height:34px!important}
.dash .obtn,.sk .obtn,.sk button,.sk .btn{height:34px}
.sk input:not([type=checkbox]):not([type=radio]):not([type=file]),.sk select,.sk textarea,.dash .rf input,.dash .rf select,.rep .rf select,.cs .cs-grp input[type=date],.cs .cs-grp select,.sk.adm .adm-fields input:not([type=checkbox]),.sk.adm .adm-user-form input,.sk.adm .adm-user-form select{height:34px!important}
.dcard,.card{padding-top:14px}.sk .card{padding-top:14px;padding-bottom:14px}
.pg-head{margin-bottom:12px}
"""


def build_css(theme):
    t = theme
    ff = FONTS[t["font"]][1]
    out = ["/* ===== theme (generated) ===== */"]
    root_common = "--t-ff:%s;--rk:%s;" % (ff, RADII[t["radius"]])
    mode = t["mode"]
    if mode == "dark":
        out.append(":root{%s%s}" % (root_common, _inputs(t, "dark")))
    else:
        out.append(":root{%s%s}" % (root_common, _inputs(t, "light")))
        if mode == "auto":
            out.append("@media(prefers-color-scheme:dark){:root{%s}}" % _inputs(t, "dark"))
    out.append(DERIVED)
    out.append(":root{%s}" % SB[t["sidebar"]])
    out.append(".side .logo .bname{color:var(--sb-ink)}")
    if t["sidebar"] != "light":
        out.append(".side .badge{background:#fff;color:#0F172A}" if t["sidebar"] == "dark" else ".side .badge{background:#fff;color:var(--t-brand)}")
    if SB_ACTIVE[t["sidebar"]]:
        out.append(SB_ACTIVE[t["sidebar"]].format(s=".side"))
    for k, v in SB.items():   # the Appearance preview can show any sidebar style
        out.append('.apv[data-sb="%s"]{%s}' % (k, v))
    out.append(":root{--zm:%s}" % SIZES[t["size"]])      # text size zoom, so full-height pages can divide it back out
    if t["size"] != "medium":
        out.append("html{zoom:%s}.side{height:calc(100vh/%s)}" % (SIZES[t["size"]], SIZES[t["size"]]))
    if t["density"] == "compact":
        out.append(DENSITY_CSS)
    # printing always stays light and plain
    out.append("@media print{:root,.pg,.dash,.sk{--t-bg:#fff;--t-card:#fff;--t-ink:#111;--t-mute:#555;--t-line:#ccc}body{background:#fff!important;color:#111}}")
    return "\n".join(out)


def mode_rewrite(css, mode):
    """The base stylesheet has dark rules inside @media(prefers-color-scheme:dark). Light = never, Dark = always, Auto = as is."""
    if mode == "auto":
        return css
    return re.sub(r"@media\s*\(\s*prefers-color-scheme\s*:\s*dark\s*\)", "@media all" if mode == "dark" else "@media not all", css)
