"""Bot Telegram stats NHL / NBA
Partie 1 : forme récente des joueurs. Partie 2 : H2H.
Variable d'environnement : BOT_TOKEN
"""
import os
import time
import html
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
from telegram import InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes

TOKEN = os.environ["BOT_TOKEN"]
PARIS, NY = ZoneInfo("Europe/Paris"), ZoneInfo("America/New_York")
SPORTS = {"nhl": "🏒 NHL", "nba": "🏀 NBA"}
STATS = {
    "nhl": [("PTS", "PTS"), ("B", "B"), ("PA", "PA"), ("TIR", "Tirs")],
    "nba": [("PTS", "PTS"), ("REB", "REB"), ("AST", "PD"), ("3PM", "3pts")],
}
MAIN = {"nhl": "TIR", "nba": "PTS"}
PAGE = 12
MENU_TEXT = "🏆 <b>Stats Bot</b>\nChoisis une section :\n\n🔞 Jouer comporte des risques. Aucun gain garanti."

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("bot")

# ---------- outils ----------
_cache = {}
_client = None


def client():
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=20, headers={"User-Agent": "Mozilla/5.0"})
    return _client


async def cached(key, ttl, fn):
    now = time.time()
    hit = _cache.get(key)
    if hit and hit[0] > now:
        return hit[1]
    try:
        val = await fn()
    except Exception:
        if hit:
            return hit[1]  # garde les anciennes données si l'API plante
        raise
    _cache[key] = (now + ttl, val)
    return val


async def jget(url, params=None, headers=None):
    r = await client().get(url, params=params, headers=headers)
    r.raise_for_status()
    return r.json()


def esc(s):
    return html.escape(str(s))


def fnum(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def hhmm(s):
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(PARIS).strftime("%H:%M")
    except Exception:
        return "?"


def sd(s):
    s = (s or "")[:10]
    return f"{s[8:10]}/{s[5:7]}"


def avg(games, key, n):
    g = games[:n]
    return sum(x.get(key, 0) for x in g) / len(g) if g else 0.0


def back_kb(data):
    return Kb([[Btn("⬅️ Retour", callback_data=data)], [Btn("🏠 Menu", callback_data="home")]])


def main_menu():
    return Kb([
        [Btn("📈 Forme des joueurs", callback_data="m:f")],
        [Btn("⚔️ Face-à-face (H2H)", callback_data="m:h")],
    ])


# ---------- matchs du jour ----------
async def nhl_matches():
    day = datetime.now(NY).strftime("%Y-%m-%d")

    async def f():
        d = await jget(f"https://api-web.nhle.com/v1/schedule/{day}")
        out = []
        for w in d.get("gameWeek", []):
            if w.get("date") != day:
                continue
            for g in w.get("games", []):
                h, a = g["homeTeam"]["abbrev"], g["awayTeam"]["abbrev"]
                out.append({"id": str(g["id"]), "time": g.get("startTimeUTC", ""),
                            "home": {"id": h, "name": h}, "away": {"id": a, "name": a}})
        return out
    return await cached(("nhl_m", day), 900, f)


async def nba_matches():
    day = datetime.now(NY).strftime("%Y%m%d")

    async def f():
        d = await jget("https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard", {"dates": day})
        out = []
        for e in d.get("events", []):
            t = {c["homeAway"]: {"id": c["team"]["id"], "name": c["team"]["abbreviation"]}
                 for c in e["competitions"][0]["competitors"]}
            out.append({"id": str(e["id"]), "time": e["date"], "home": t["home"], "away": t["away"]})
        return out
    return await cached(("nba_m", day), 900, f)


async def get_matches(sport):
    ms = await {"nhl": nhl_matches, "nba": nba_matches}[sport]()
    return sorted(ms, key=lambda m: m["time"])


async def find_match(sport, mid):
    for m in await get_matches(sport):
        if m["id"] == mid:
            return m
    raise KeyError(mid)


# ---------- joueurs ----------
async def team_players(sport, team):
    async def f():
        out = []
        if sport == "nhl":
            d = await jget(f"https://api-web.nhle.com/v1/roster/{team['id']}/current")
            for k in ("forwards", "defensemen"):
                for p in d.get(k, []):
                    nm = f'{p["firstName"]["default"]} {p["lastName"]["default"]}'
                    out.append({"id": str(p["id"]), "name": nm, "pos": p.get("positionCode", "")})
        else:
            d = await jget(f"https://site.api.espn.com/apis/site/v2/sports/basketball/nba/teams/{team['id']}/roster")
            items = []
            for a in d.get("athletes", []):
                items.extend(a["items"] if "items" in a else [a])
            for p in items:
                out.append({"id": str(p["id"]), "name": p.get("displayName") or p.get("fullName", "?"),
                            "pos": (p.get("position") or {}).get("abbreviation", "")})
        out.sort(key=lambda p: p["name"])
        for p in out:
            p["label"] = f'{p["name"]} ({p["pos"]})' if p["pos"] else p["name"]
        return out
    return await cached(("roster", sport, team["id"]), 12 * 3600, f)


async def nhl_form(pid):
    async def f():
        d = await jget(f"https://api-web.nhle.com/v1/player/{pid}/game-log/now")
        games = []
        for g in d.get("gameLog", [])[:15]:
            pre = "vs " if g.get("homeRoadFlag") == "H" else "@ "
            games.append({"date": g.get("gameDate", ""), "opp": pre + g.get("opponentAbbrev", "?"),
                          "PTS": g.get("points", 0), "B": g.get("goals", 0),
                          "PA": g.get("assists", 0), "TIR": g.get("shots", 0)})
        return games
    return await cached(("nhl_f", pid), 1800, f)


async def nba_form(pid):
    async def f():
        d = await jget(f"https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba/athletes/{pid}/gamelog")
        names = d.get("names", [])

        def ix(*opts):
            for o in opts:
                if o in names:
                    return names.index(o)
            return None
        iP, iR, iA = ix("points"), ix("totalRebounds", "rebounds"), ix("assists")
        i3 = ix("threePointFieldGoalsMade-threePointFieldGoalsAttempted")

        def val(s, i):
            return fnum(s[i]) if i is not None and i < len(s) else 0.0
        meta = d.get("events", {})
        games = []
        for st in d.get("seasonTypes", []):
            for cat in st.get("categories", []):
                for ev in cat.get("events", []):
                    s = ev.get("stats") or []
                    if not s:
                        continue
                    m = meta.get(str(ev.get("eventId")), {})
                    three = 0.0
                    if i3 is not None and i3 < len(s):
                        three = fnum(str(s[i3]).split("-")[0])
                    games.append({
                        "date": (m.get("gameDate") or "")[:10],
                        "opp": f'{m.get("atVs", "vs")} {(m.get("opponent") or {}).get("abbreviation", "?")}',
                        "PTS": val(s, iP), "REB": val(s, iR), "AST": val(s, iA), "3PM": three})
        games.sort(key=lambda g: g["date"], reverse=True)
        return games[:15]
    return await cached(("nba_f", pid), 1800, f)


def player_card(sport, name, pos, opp, games):
    defs = STATS[sport]
    head = f"<b>{esc(name)}</b> {esc(pos)}\nAdversaire du jour : {esc(opp)}\n"
    if not games:
        return head + "\nPas de données récentes."
    lines = [head]
    n5 = min(5, len(games))
    lines.append(f"<b>Moyenne {n5} derniers</b>\n" + " · ".join(f"{lab} {avg(games, k, 5):.1f}" for k, lab in defs))
    if len(games) >= 10:
        lines.append("<b>Moyenne 10 derniers</b>\n" + " · ".join(f"{lab} {avg(games, k, 10):.1f}" for k, lab in defs))
        a5, a10 = avg(games, MAIN[sport], 5), avg(games, MAIN[sport], 10)
        if a10 > 0:
            tag = "📈 en hausse" if a5 > a10 * 1.1 else "📉 en baisse" if a5 < a10 * 0.9 else "➡️ stable"
            lab = dict(defs)[MAIN[sport]]
            lines.append(f"Tendance ({lab}) : {tag}")
    lines.append("\n<b>Derniers matchs</b>")
    for g in games[:5]:
        lines.append(f"{sd(g['date'])} {esc(g['opp'])} : " + " · ".join(f"{g.get(k, 0):g} {lab}" for k, lab in defs))
    return "\n".join(lines)


# ---------- H2H ----------
def nhl_year():
    n = datetime.now(NY)
    return n.year if n.month >= 9 else n.year - 1


async def nhl_h2h(a, b):
    async def f():
        out = []
        y = nhl_year()
        for yr in (y, y - 1):
            d = await jget(f"https://api-web.nhle.com/v1/club-schedule-season/{a['id']}/{yr}{yr + 1}")
            for g in d.get("games", []):
                if g.get("gameState") not in ("OFF", "FINAL") or g.get("gameType") not in (2, 3):
                    continue
                h, w = g["homeTeam"], g["awayTeam"]
                if b["id"] not in (h["abbrev"], w["abbrev"]):
                    continue
                out.append({"date": g["gameDate"], "h": h["abbrev"], "sh": h.get("score", 0),
                            "a": w["abbrev"], "sa": w.get("score", 0)})
        out.sort(key=lambda e: e["date"], reverse=True)
        return out[:5]
    return await cached(("nhl_h2h", a["id"], b["id"]), 6 * 3600, f)


def espn_score(c):
    v = c.get("score")
    if isinstance(v, dict):
        v = v.get("value", v.get("displayValue"))
    return int(fnum(v))


async def nba_h2h(a, b):
    async def f():
        out = []
        n = datetime.now(NY)
        y = n.year + (1 if n.month >= 10 else 0)
        for yr in (y, y - 1):
            d = await jget(f"https://site.api.espn.com/apis/site/v2/sports/basketball/nba/teams/{a['id']}/schedule",
                           {"season": yr})
            for e in d.get("events", []):
                comp = e["competitions"][0]
                if not comp["status"]["type"].get("completed"):
                    continue
                cs = {c["homeAway"]: c for c in comp["competitors"]}
                if b["id"] not in (cs["home"]["team"]["id"], cs["away"]["team"]["id"]):
                    continue
                nm = lambda c: c["team"].get("abbreviation") or c["team"].get("displayName", "?")
                out.append({"date": e["date"], "h": nm(cs["home"]), "sh": espn_score(cs["home"]),
                            "a": nm(cs["away"]), "sa": espn_score(cs["away"])})
        out.sort(key=lambda e: e["date"], reverse=True)
        return out[:5]
    return await cached(("nba_h2h", a["id"], b["id"]), 6 * 3600, f)


async def h2h_page(sport, m):
    a, b = m["home"], m["away"]
    rows = await {"nhl": nhl_h2h, "nba": nba_h2h}[sport](a, b)
    head = f"⚔️ <b>{esc(a['name'])} vs {esc(b['name'])}</b>\n🕐 {hhmm(m['time'])} (heure FR)\n"
    if not rows:
        return head + "\nAucun face-à-face récent trouvé.", back_kb(f"s:h:{sport}")
    wins = {a["name"]: 0, b["name"]: 0}
    draws = 0
    for e in rows:
        if e["sh"] > e["sa"]:
            wins[e["h"]] = wins.get(e["h"], 0) + 1
        elif e["sa"] > e["sh"]:
            wins[e["a"]] = wins.get(e["a"], 0) + 1
        else:
            draws += 1
    unit = "points" if sport == "nba" else "buts"
    total = sum(e["sh"] + e["sa"] for e in rows) / len(rows)
    lines = [head, f"<b>{len(rows)} derniers face-à-face</b>"]
    for e in rows:
        lines.append(f"{sd(e['date'])} · {esc(e['h'])} <b>{e['sh']}-{e['sa']}</b> {esc(e['a'])}")
    bilan = f"{esc(a['name'])} {wins.get(a['name'], 0)} V · {esc(b['name'])} {wins.get(b['name'], 0)} V"
    if draws:
        bilan += f" · {draws} nul(s)"
    lines += ["", f"<b>Bilan</b> : {bilan}", f"<b>Total moyen</b> : {total:.1f} {unit}/match"]
    return "\n".join(lines), back_kb(f"s:h:{sport}")


# ---------- écrans ----------
def title(m):
    return f"<b>{esc(m['home']['name'])} - {esc(m['away']['name'])}</b>\n🕐 {hhmm(m['time'])} (heure FR)"


def sport_menu(mode):
    rows = [[Btn(lab, callback_data=f"s:{mode}:{k}")] for k, lab in SPORTS.items()]
    rows.append([Btn("🏠 Menu", callback_data="home")])
    txt = "📈 <b>Forme des joueurs</b>\nChoisis un sport :" if mode == "f" else "⚔️ <b>H2H</b>\nChoisis un sport :"
    return txt, Kb(rows)


async def match_list(mode, sport):
    ms = await get_matches(sport)
    if not ms:
        return f"{SPORTS[sport]} : aucun match aujourd'hui.", back_kb(f"m:{mode}")
    rows = [[Btn(f"{hhmm(m['time'])} {m['home']['name']} - {m['away']['name']}",
                 callback_data=f"g:{mode}:{sport}:{m['id']}")] for m in ms]
    rows.append([Btn("⬅️ Retour", callback_data=f"m:{mode}")])
    return f"{SPORTS[sport]} — matchs du jour ({len(ms)}) :", Kb(rows)


async def match_page(mode, sport, mid):
    m = await find_match(sport, mid)
    if mode == "h":
        return await h2h_page(sport, m)
    rows = [[Btn(f"👕 {m['home']['name']}", callback_data=f"t:{sport}:{mid}:h:0"),
             Btn(f"👕 {m['away']['name']}", callback_data=f"t:{sport}:{mid}:a:0")],
            [Btn("⬅️ Retour", callback_data=f"s:f:{sport}")]]
    return title(m) + "\n\nChoisis une équipe :", Kb(rows)


async def team_page(sport, mid, side, page):
    m = await find_match(sport, mid)
    team = m["home" if side == "h" else "away"]
    players = await team_players(sport, team)
    if not players:
        return f"Aucun joueur trouvé pour {esc(team['name'])}.", back_kb(f"g:f:{sport}:{mid}")
    chunk = players[page * PAGE:(page + 1) * PAGE]
    rows = []
    for i in range(0, len(chunk), 2):
        rows.append([Btn(p["label"], callback_data=f"p:{sport}:{mid}:{side}:{p['id']}") for p in chunk[i:i + 2]])
    nav = []
    if page > 0:
        nav.append(Btn("◀️", callback_data=f"t:{sport}:{mid}:{side}:{page - 1}"))
    if (page + 1) * PAGE < len(players):
        nav.append(Btn("▶️", callback_data=f"t:{sport}:{mid}:{side}:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([Btn("⬅️ Match", callback_data=f"g:f:{sport}:{mid}")])
    return f"<b>{esc(team['name'])}</b> — {len(players)} joueurs\nChoisis une fiche :", Kb(rows)


async def player_page(sport, mid, side, pid):
    m = await find_match(sport, mid)
    team = m["home" if side == "h" else "away"]
    opp = m["away" if side == "h" else "home"]
    info = next((p for p in await team_players(sport, team) if p["id"] == pid), {"name": "Joueur", "pos": ""})
    games = await (nhl_form(pid) if sport == "nhl" else nba_form(pid))
    rows = [[Btn("⬅️ Équipe", callback_data=f"t:{sport}:{mid}:{side}:0")], [Btn("🏠 Menu", callback_data="home")]]
    return player_card(sport, info["name"], info["pos"], opp["name"], games), Kb(rows)


async def dispatch(p):
    k = p[0]
    if k == "home":
        return MENU_TEXT, main_menu()
    if k == "m":
        return sport_menu(p[1])
    if k == "s":
        return await match_list(p[1], p[2])
    if k == "g":
        return await match_page(p[1], p[2], p[3])
    if k == "t":
        return await team_page(p[1], p[2], p[3], int(p[4]))
    if k == "p":
        return await player_page(p[1], p[2], p[3], p[4])
    raise ValueError(k)


async def router(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    try:
        text, kb = await dispatch(q.data.split(":"))
    except Exception:
        log.exception("erreur")
        text = "⚠️ Données indisponibles pour l'instant. Réessaie dans quelques minutes."
        kb = Kb([[Btn("🏠 Menu", callback_data="home")]])
    try:
        await q.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb, disable_web_page_preview=True)
    except BadRequest as e:
        if "not modified" not in str(e).lower():
            raise


async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(MENU_TEXT, parse_mode=ParseMode.HTML, reply_markup=main_menu())


def main():
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler(["start", "menu"], start))
    app.add_handler(CallbackQueryHandler(router))
    app.run_polling()


if __name__ == "__main__":
    main()