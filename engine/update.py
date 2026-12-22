"""Motor de The Wall Street Panza.

Lee los 6 perfiles de Investopedia, añade la jornada del día a los datos de
index.html, recalcula las carteras y las probabilidades, y guarda el archivo.
El workflow de GitHub Actions hace commit y GitHub Pages publica la web.

Variables de entorno (secretos de GitHub):
  INVESTOPEDIA_EMAIL, INVESTOPEDIA_PASSWORD
Opcional:
  FORCE=1  -> ejecuta aunque no sea día de bolsa o aún no sea la hora.
"""
import json
import os
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import requests
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "index.html"
NY = ZoneInfo("America/New_York")

# Equipos: nombre en la liga -> id de cartera en Investopedia (None = tu propia cartera)
TEAMS = {
    "JGCap": None,
    "Aman_Sachs": 12771899,
    "RCentro88": 12752749,
    "Patigc7": 12755502,
    "Lufv": 12735794,
    "TelmoBuffet": 12751143,
}

HOLIDAYS = {
    "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19",
    "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25",
    "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18",
    "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24",
}
SEASON_END = date(2027, 12, 31)
DIAS = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"]
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
         "septiembre", "octubre", "noviembre", "diciembre"]
MES3 = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]


def trading_day(d: date) -> bool:
    return d.weekday() < 5 and d.isoformat() not in HOLIDAYS


def next_trading_day(d: date) -> date:
    d += timedelta(days=1)
    while not trading_day(d):
        d += timedelta(days=1)
    return d


def trading_days_left(after: date) -> int:
    n, d = 0, after
    while True:
        d = next_trading_day(d)
        if d > SEASON_END:
            return n
        n += 1


# ---------------------------------------------------------------- datos
def load():
    html = INDEX.read_text(encoding="utf-8")
    m = re.search(r'(<script id="data" type="application/json">)(.*?)(</script>)', html, re.S)
    return html, m, json.loads(m.group(2))


def save(html, m, data):
    body = "\n" + json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    INDEX.write_text(html[: m.start(2)] + body + html[m.end(2):], encoding="utf-8")


# ---------------------------------------------------------- Investopedia
MONEY = re.compile(r"-?\$?-?[\d,]+\.\d+")


def money(txt):
    return float(txt.replace("$", "").replace(",", ""))


def login(page):
    email, pwd = os.environ["INVESTOPEDIA_EMAIL"], os.environ["INVESTOPEDIA_PASSWORD"]
    page.goto("https://www.investopedia.com/simulator/portfolio")
    # O ya hay sesión, o redirige al login de Keycloak (auth.investopedia.com)
    for _ in range(60):
        if "auth.investopedia.com" in page.url or "ACCOUNT VALUE" in page.inner_text("body"):
            break
        page.wait_for_timeout(1000)
    if "auth.investopedia.com" not in page.url:
        print("Sin redirección a login; URL:", page.url.split("?")[0])
        return
    page.wait_for_selector("#username", state="attached", timeout=30000)
    btn = page.locator(".login__button--email")
    if btn.count() and btn.first.is_visible():
        btn.first.click()
    page.wait_for_selector("#username", state="visible", timeout=30000)
    page.fill("#username", email)
    page.click("#kc-login")
    page.wait_for_selector("input[type=password]", state="visible", timeout=30000)
    page.fill("input[type=password]", pwd)
    if page.locator("#kc-login").count():
        page.click("#kc-login")
    else:
        page.keyboard.press("Enter")
    page.wait_for_url("**/simulator/**", timeout=60000)
    page.goto("https://www.investopedia.com/simulator/portfolio")
    page.wait_for_selector("text=ACCOUNT VALUE", timeout=60000)


def read_portfolio(page, pid):
    url = ("https://www.investopedia.com/simulator/portfolio" if pid is None else
           f"https://www.investopedia.com/simulator/games/user-portfolio?portfolio={pid}")
    page.goto(url)
    page.wait_for_selector("text=ACCOUNT VALUE", timeout=60000)
    page.wait_for_timeout(2500)
    text = page.inner_text("body")
    after = text[text.index("ACCOUNT VALUE"):]
    value = money(MONEY.search(after).group(0))
    # Tabla de posiciones: filas con >= 7 celdas cuyo primer texto es un ticker
    rows = page.eval_on_selector_all(
        "table tr",
        "trs => trs.map(tr => [...tr.querySelectorAll('td')].map(td => td.innerText.trim()))",
    )
    holdings = []
    for c in rows:
        if len(c) < 7 or not re.fullmatch(r"[A-Z.]{1,6}", c[0] or ""):
            continue
        try:
            sym, name = c[0], c[1]
            price, cost = money(MONEY.search(c[2]).group(0)), money(MONEY.search(c[4]).group(0))
            qty = int(float(c[5].replace(",", "")))
        except (AttributeError, ValueError):
            continue
        if "Stop" in c[2] or qty <= 0:
            continue
        holdings.append([sym, name.split(" - ")[0][:40], qty, round(cost, 2), round(price, 2)])
    # Quita duplicados (la tabla de órdenes pendientes no tiene 7 columnas de este tipo)
    seen, uniq = set(), []
    for h in holdings:
        if h[0] not in seen:
            seen.add(h[0]); uniq.append(h)
    return value, uniq


# --------------------------------------------------------- probabilidades
def yahoo_closes(sym):
    r = requests.get(f"https://query2.finance.yahoo.com/v8/finance/chart/{sym}",
                     params={"range": "1y", "interval": "1d"},
                     headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
    res = r.json()["chart"]["result"][0]
    out = {}
    for t, c in zip(res["timestamp"], res["indicators"]["quote"][0]["close"]):
        if c is not None:
            out[datetime.fromtimestamp(t, NY).date().isoformat()] = c
    return out


def results_wl(names, V):
    """W/L por jornada con las mismas reglas que la web."""
    res = {k: [] for k in names}
    n = len(next(iter(V.values())))
    for i in range(1, n):
        R = {k: V[k][i] / V[k][i - 1] - 1 for k in names
             if V[k][i] is not None and V[k][i - 1] is not None}
        if not R:
            continue
        top, bot = max(R.values()), min(R.values())
        nb = list(R.values()).count(bot)
        for k in names:
            if k not in R:
                res[k].append("x")
            elif R[k] == top:
                res[k].append("W")
            elif R[k] == bot and nb == 1 and len(R) > 1:
                res[k].append("L")
            else:
                res[k].append("-")
    return res


def season_mc(cur, W0, BS, CS, sig, D, S=20000, rho=0.55, seed=7, port=None):
    """Simula D jornadas. Si port (N x 6) se da, remuestrea días históricos; si no, normal correlada."""
    rng = np.random.default_rng(seed)
    win = np.zeros(6); mw = np.zeros(6); st = np.zeros(6)
    batch = 2000
    for _ in range(S // batch):
        if port is not None:
            idx = rng.integers(0, port.shape[0], size=(batch, D))
            r = port[idx]
        else:
            m = rng.standard_normal((batch, D, 1)); e = rng.standard_normal((batch, D, 6))
            r = sig * (np.sqrt(rho) * m + np.sqrt(1 - rho) * e) + 0.0004
        v = cur * np.prod(1 + r, axis=1)
        np.add.at(win, np.argmax(v, 1), 1)
        top = np.argmax(r, 2)
        w = W0 + np.stack([(top == k).sum(1) for k in range(6)], 1)
        tie = (w == w.max(1, keepdims=True)); mw += (tie / tie.sum(1, keepdims=True)).sum(0)
        best = np.tile(BS, (batch, 1)).astype(float); c = np.tile(CS, (batch, 1))
        for t in range(D):
            isw = top[:, t][:, None] == np.arange(6)
            c = np.where(isw, c + 1, 0); best = np.maximum(best, c)
        tie = (best == best.max(1, keepdims=True)); st += (tie / tie.sum(1, keepdims=True)).sum(0)
    f = lambda a: a / a.sum() * 100
    return f(win), f(mw), f(st)


def round100(d):
    """Redondea a enteros que sumen 100."""
    items = sorted(d.items(), key=lambda x: -x[1])
    ints = {k: int(v) for k, v in items}
    rest = 100 - sum(ints.values())
    for k, v in sorted(items, key=lambda x: -(x[1] - int(x[1])))[:rest]:
        ints[k] += 1
    return dict(sorted(ints.items(), key=lambda x: -x[1]))


def probabilities(data, today):
    names = [p["name"] for p in data["players"]]
    V = {p["name"]: p["values"] for p in data["players"]}
    H = data["holdings"]
    cur = np.array([[v for v in V[k] if v is not None][-1] for k in names])
    res = results_wl(names, V)
    W0 = np.array([res[k].count("W") for k in names])
    def best_streak(r):
        b = c = 0
        for x in r:
            c = c + 1 if x == "W" else 0; b = max(b, c)
        return b
    def cur_streak(r):
        c = 0
        for x in reversed(r):
            if x != "W": break
            c += 1
        return c
    BS = np.array([best_streak(res[k]) for k in names]); CS = np.array([cur_streak(res[k]) for k in names])
    # Rentabilidades históricas de cada cartera actual
    tick = sorted({h[0] for k in names for h in H.get(k, [])} | {"SPY"})
    closes = {}
    for s in tick:
        try:
            closes[s] = yahoo_closes(s)
        except Exception:
            closes[s] = {}
    days = sorted(closes["SPY"])
    def rets(s):
        c = closes.get(s, {})
        return np.array([(c[days[i]] / c[days[i - 1]] - 1) if days[i] in c and days[i - 1] in c else np.nan
                         for i in range(1, len(days))])
    R = {s: rets(s) for s in tick}
    spy = R["SPY"]; mS = np.nanmean(spy)
    for s in tick:  # huecos (valores recién salidos a bolsa): usa SPY escalado
        r = R[s]; ok = ~np.isnan(r)
        if ok.sum() < len(r):
            scale = (np.nanstd(r) / np.nanstd(spy[ok])) if ok.sum() > 5 else 2.0
            r[~ok] = spy[~ok] * scale
        R[s] = r - np.nanmean(r) + mS
    port = np.zeros((len(days) - 1, 6))
    for k_i, k in enumerate(names):
        val = cur[k_i]
        for sym, _, qty, _, price in H.get(k, []):
            port[:, k_i] += qty * price / val * R[sym]
    vol = port.std(0)
    # Próxima jornada: últimos 120 días
    last = port[-120:]
    nxt = np.bincount(np.argmax(last, 1), minlength=6) / len(last) * 100
    # Temporada: 3 escenarios
    D = trading_days_left(today)
    realized = []
    for k in names:
        v = [x for x in V[k] if x is not None]
        r = np.diff(v) / np.array(v[:-1]); r = r[r != 0] if (r == 0).sum() > 2 else r
        realized.append(r.std() if len(r) > 2 else vol[names.index(k)])
    A = season_mc(cur, W0, BS, CS, None, D, port=port)
    B = season_mc(cur, W0, BS, CS, np.array(realized), D)
    C = season_mc(cur, W0, BS, CS, np.full(6, float(np.mean(realized))), D, seed=11)
    fin = [(A[j] + B[j] + C[j]) / 3 for j in range(3)]
    old = data.get("probs", {}).get("profile", {})
    profile = {}
    for k_i, k in enumerate(names):
        hs = sorted(H.get(k, []), key=lambda h: -h[2] * h[4])
        inv = sum(h[2] * h[4] for h in hs); cash = max(0.0, 1 - inv / cur[k_i]) * 100
        top = ", ".join(h[0] for h in hs[:4])
        desc = f"{len(hs)} valores ({top}), {cash:.0f} % en efectivo"
        label = (old.get(k) or [None])[0] or "Inversor"
        profile[k] = [label, desc, f"{vol[k_i] * 100:.1f} %".replace(".", ",")]
    profile = dict(sorted(profile.items(), key=lambda x: -float(x[1][2].split()[0].replace(",", "."))))
    nd = next_trading_day(today)
    return {
        "asof": f"tras el cierre del {today.day} {MES3[today.month - 1]}",
        "next_label": f"{DIAS[nd.weekday()]} {nd.day} {MES3[nd.month - 1]}",
        "next": round100(dict(zip(names, nxt))),
        "winner": round100(dict(zip(names, fin[0]))),
        "jornadas": round100(dict(zip(names, fin[1]))),
        "racha": round100(dict(zip(names, fin[2]))),
        "profile": profile,
        "days_left": D,
    }


# ------------------------------------------------------------------ main
def main():
    now = datetime.now(NY)
    today = now.date()
    force = os.environ.get("FORCE") == "1"
    if not force and (not trading_day(today) or now.hour * 60 + now.minute < 16 * 60 + 15):
        print("No es día de bolsa o aún no ha cerrado; nada que hacer.")
        return 0
    html, m, data = load()
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1366, "height": 900})
        page.on("response", lambda r: "investopedia.com" in r.url and r.request.resource_type == "document"
                and print("HTTP", r.status, r.url.split("?")[0], r.headers.get("server", "")))
        try:
            login(page)
            read = {name: read_portfolio(page, pid) for name, pid in TEAMS.items()}
        except Exception:
            page.screenshot(path="debug.png")
            print("URL al fallar:", page.url.split("?")[0])
            try:
                body = page.inner_text("body")
                print("TEXTO:", re.sub(r"\s+", " ", body)[:1500])
                html = page.content()
                print("TITULO:", page.title(), "| HTML bytes:", len(html))
                print("HTML:", re.sub(r"\s+", " ", html)[:800])
            except Exception as e2:
                print("sin texto", e2)
            raise
        finally:
            browser.close()
    if os.environ.get("DRY") == "1":
        print("PRUEBA (no se guarda nada):")
        for k, r in read.items():
            print(" ", k, r[0], "| posiciones:", len(r[1]))
        return 0
    iso = today.isoformat()
    if data["dates"][-1] != iso:
        data["dates"].append(iso)
        for p in data["players"]:
            p["values"].append(None)
    for p in data["players"]:
        if p["name"] in read:
            p["values"][-1] = round(read[p["name"]][0], 2)
    data["holdings"] = {n: h for n, (_, h) in read.items()}
    data["holdings_asof"] = f"cierre del {today.day} {MES3[today.month - 1]}"
    data["updated"] = f"{DIAS[today.weekday()]} {today.day} de {MESES[today.month - 1]}, cierre de Wall Street"
    try:
        data["probs"] = probabilities(data, today)
    except Exception as e:  # las probabilidades no deben tumbar la actualización
        print("Aviso: no se pudieron recalcular las probabilidades:", e)
    save(html, m, data)
    for n, (v, h) in read.items():
        print(f"{n:12s} {v:12,.2f}  {len(h)} posiciones")
    return 0


if __name__ == "__main__":
    sys.exit(main())
