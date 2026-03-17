import os, json, asyncio, logging, colorsys, random
from datetime import datetime, timezone
from io import BytesIO
import discord
from discord.ext import commands
import aiohttp
import aiosqlite
from colorthief import ColorThief

# === КОНФИГУРАЦИЯ ===
DISCORD_TOKEN = "."
OSU_CLIENT_ID = "."
OSU_CLIENT_SECRET = "."
DATABASE_PATH = "bot_data.db"
MY_DISCORD_ID = .

# === РОЛИ (Mania & Standard) ===
DIGIT_MODE_ROLES = {
    "mania": {
        4: 1480623754240331886, 
        5: 1480619551422025954, 
        6: 1480622189412745387,
    },
    "osu": {
        4: 1480961858847506485,
        5: 1480961445142200481,
        6: 1480962512336846888,
    }
}

class OsuAPI:
    def __init__(self, client_id, client_secret):
        self.client_id, self.client_secret = client_id, client_secret
        self.token, self.expires, self.session = None, 0, None

    async def ensure_session(self):
        if self.session is None or self.session.closed:
            self.session = aiohttp.ClientSession()

    async def get_token(self):
        await self.ensure_session()
        if self.token and datetime.now(timezone.utc).timestamp() < self.expires: return self.token
        async with self.session.post("https://osu.ppy.sh/oauth/token", data={
            "client_id": self.client_id, "client_secret": self.client_secret, 
            "grant_type": "client_credentials", "scope": "public"
        }) as r:
            res = await r.json()
            self.token, self.expires = res["access_token"], datetime.now(timezone.utc).timestamp() + res["expires_in"] - 60
            return self.token

    async def request(self, endpoint):
        await self.ensure_session()
        token = await self.get_token()
        async with self.session.get(f"https://osu.ppy.sh/api/v2/{endpoint}", headers={"Authorization": f"Bearer {token}"}) as r:
            return await r.json() if r.status == 200 else None

async def init_db():
    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute("CREATE TABLE IF NOT EXISTS users (discord_id INTEGER PRIMARY KEY, osu_username TEXT, osu_id INTEGER)")
        await db.execute("""
            CREATE TABLE IF NOT EXISTS maps (
                map_id INTEGER PRIMARY KEY, title TEXT, artist TEXT, sr REAL, mode TEXT, 
                image_url TEXT, bpm REAL, key_count INTEGER, 
                circles INTEGER, sliders INTEGER, length INTEGER
            )
        """)
        await db.commit()

async def get_ambient(url, session):
    try:
        async with session.get(url) as r:
            p = ColorThief(BytesIO(await r.read())).get_palette(3)
        return discord.Color.from_rgb(*max(p, key=lambda c: colorsys.rgb_to_hls(c[0]/255, c[1]/255, c[2]/255)[2]))
    except: return discord.Color.blue()

SR_EMOJIS = {
    1: "<:mania1:1482990695643086848>", 2: "<:mania2:1482990697052377098>",
    3: "<:mania3:1482990694305108018>", 4: "<:mania4:1482990698868510720>",
    5: "<:mania5:1482990693176705044>", 6: "<:mania6:1482990686436589650>",
    7: "<:mania7:1482990692010688562>", 8: "<:mania8:1482990690538491985>",
    9: "<:mania9:1482990689288585327>", 10: "<:mania10:1482990687921115206>"
}

def get_sr_emoji(sr):
    stars = int(sr)
    if stars < 1: stars = 1
    if stars > 10: stars = 10
    return SR_EMOJIS.get(stars, "⭐")

def get_math_pattern(circles, sliders, length, bpm, keys, mode="mania"):
    total_notes = circles + sliders
    if total_notes == 0 or length == 0: return "Unknown"
    
    if mode == "mania":
        ln_ratio = sliders / total_notes
        if ln_ratio >= 0.35: return f"Full LN ({int(ln_ratio*100)}%)"
        elif ln_ratio >= 0.15: return f"Hybrid / LN-heavy ({int(ln_ratio*100)}%)"
        nps = total_notes / length
        bps = bpm / 60 if bpm > 0 else 1
        notes_per_beat = nps / bps
        if keys <= 5:
            if notes_per_beat >= 5.5: return "Dense Chordjack / Handstream"
            elif notes_per_beat >= 4.3: return "Jumpstream / Chordjack"
            elif bpm > 200: return "Speed / Stream"
            else: return "Rice / Tech"
        else:
            if notes_per_beat >= 8.0: return "Dense Chordjack / Bracket"
            elif notes_per_beat >= 6.0: return "Chordstream"
            elif bpm > 190: return "Speed / Stairs"
            else: return "Rice / Tech"
    elif mode == "osu":
        return "Jumps / Streams" if (circles/total_notes) > 0.6 else "Balanced / Tech"
    elif mode == "taiko":
        return "Stamina / Finisher" if bpm > 200 else "Rhythmic"
    return "Standard"

class AmbientBot(commands.Bot):
    def __init__(self):
        activity = discord.Game(name="/setprofile for discord linked")
        super().__init__(
            command_prefix="!", 
            intents=discord.Intents.all(),
            activity=activity,
            status=discord.Status.do_not_disturb
        )
        self.osu = OsuAPI(OSU_CLIENT_ID, OSU_CLIENT_SECRET)

    async def setup_hook(self):
        await self.osu.ensure_session()
        await init_db()

bot = AmbientBot()

def is_owner_or_admin():
    async def predicate(ctx):
        return ctx.author.guild_permissions.administrator or ctx.author.id == MY_DISCORD_ID
    return commands.check(predicate)

# === КОМАНДЫ ===

@bot.hybrid_command(name="setprofile")
async def setprofile(ctx, username: str):
    await ctx.defer()
    data = await bot.osu.request(f"users/{username}")
    if not data: return await ctx.send("Игрок не найден в базе osu!.")
    
    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute(
            "INSERT INTO users (discord_id, osu_username, osu_id) VALUES (?, ?, ?) "
            "ON CONFLICT(discord_id) DO UPDATE SET osu_username=excluded.osu_username, osu_id=excluded.osu_id", 
            (ctx.author.id, data['username'], data['id'])
        )
        await db.commit()

    status_msg = ""
    if ctx.guild:
        playmode = data.get("playmode", "osu")
        stats = data.get("statistics", {})
        rank = stats.get("global_rank")

        if rank:
            digit_count = len(str(rank))
            role_id = DIGIT_MODE_ROLES.get(playmode, {}).get(digit_count)
            if role_id:
                target_role = ctx.guild.get_role(role_id)
                if target_role:
                    try:
                        all_digit_ids = [rid for m in DIGIT_MODE_ROLES.values() for rid in m.values()]
                        roles_to_remove = [r for r in ctx.author.roles if r.id in all_digit_ids]
                        if roles_to_remove: await ctx.author.remove_roles(*roles_to_remove)
                        await ctx.author.add_roles(target_role)
                        status_msg = f"✅ Тебе выдана роль **{target_role.name}**."
                    except discord.Forbidden:
                        status_msg = "❌ Ошибка: Передвинь роль бота ВЫШЕ в настройках!"
        else: status_msg = "❌ Не удалось определить ранг."

    await ctx.send(f"<:Poi_Happy:1482982844115583049> Профиль **{data['username']}** привязан!\n{status_msg}")

@bot.hybrid_command(name="profile")
@discord.app_commands.choices(mode=[
    discord.app_commands.Choice(name="Standard (osu!)", value="osu"),
    discord.app_commands.Choice(name="Mania", value="mania"),
    discord.app_commands.Choice(name="Taiko", value="taiko"),
    discord.app_commands.Choice(name="Catch (fruits)", value="fruits")
])
async def profile(ctx, username: str = None, mode: str = None):
    """Просмотр профиля игрока. Можно выбрать режим."""
    await ctx.defer()
    
    # 1. Определяем цель
    if not username:
        async with aiosqlite.connect(DATABASE_PATH) as db:
            async with db.execute("SELECT osu_username FROM users WHERE discord_id=?", (ctx.author.id,)) as c:
                row = await c.fetchone()
        if not row: return await ctx.send("Сначала привяжи профиль: `/setprofile`.")
        target = row[0]
    else: target = username

    # 2. Определяем режим (если не выбран, берем инфу из профиля)
    if not mode:
        u_base = await bot.osu.request(f"users/{target}")
        mode = u_base.get('playmode', 'mania') if u_base else 'mania'

    # 3. Запрос данных
    u = await bot.osu.request(f"users/{target}/{mode}")
    if not u or 'error' in u: return await ctx.send(f"Игрок не найден в режиме `{mode}`.")

    s = u.get('statistics', {})
    level = s.get('level', {}).get('current', 0) + s.get('level', {}).get('progress', 0) / 100
    grades = s.get('grade_counts', {})
    ss_count = grades.get('ss', 0) + grades.get('ssh', 0)
    s_count = grades.get('s', 0) + grades.get('sh', 0)

    desc = f"**Mode:** `{mode.capitalize()}`\n"
    desc += f"**Accuracy:** {s.get('hit_accuracy', 0):.2f}% • **Level:** {level:.2f}\n"
    desc += f"**Playcount:** {s.get('play_count', 0):,} ({s.get('play_time', 0)//3600} hrs)\n"
    desc += f"**Total Hits:** {s.get('total_hits', 0):,}\n"
    desc += f"**Grades:** 👑 **SS:** {ss_count} | ⭐ **S:** {s_count}\n"
    if u.get('rank_highest'): desc += f"**Peak rank:** #{u['rank_highest']['rank']} ({u['rank_highest']['updated_at'][:10]})\n"
    desc += f"**Medals:** {len(u.get('user_achievements', []))}\n\n"

    # 4. Top-100 Stats
    best = await bot.osu.request(f"users/{u['id']}/scores/best?limit=100&mode={mode}")
    if best:
        pps = [x['pp'] for x in best if x['pp']]
        accs = [x['accuracy'] * 100 for x in best]
        stars = [x['beatmap']['difficulty_rating'] for x in best]
        table = f"```text\n             | Minimum | Average | Maximum\n-------------+---------+---------+---------\n"
        table += f"Accuracy     | {min(accs):>6.2f}% | {sum(accs)/len(accs):>6.2f}% | {max(accs):>6.2f}%\n"
        table += f"PP           | {min(pps):>7.2f} | {sum(pps)/len(pps):>7.2f} | {max(pps):>7.2f}\n"
        table += f"Stars        | {min(stars):>7.2f}*| {sum(stars)/len(stars):>7.2f}*| {max(stars):>7.2f}*\n```"
        desc += f"<:mania0:1482985501265887393> **Top100 statistics ({mode.capitalize()}):**\n{table}"

    embed = discord.Embed(description=desc, color=0x3498db)
    embed.set_thumbnail(url=u['avatar_url'])
    rank_str = f"{u['username']}: {s.get('pp', 0):,.2f}pp (#{s.get('global_rank', 0)} | {u['country_code']}{s.get('country_rank', 0)})"
    embed.set_author(name=rank_str, icon_url=f"https://flagcdn.com/w80/{u['country_code'].lower()}.png")
    embed.set_footer(text=f"ID: {u['id']} • Joined: {u['join_date'][:10]}")
    await ctx.send(embed=embed)

@bot.hybrid_command(name="recommend")
@discord.app_commands.describe(
    keys="Выберите количество клавиш (4K или 7K)"
)
@discord.app_commands.choices(
    keys=[
        discord.app_commands.Choice(name="4K", value=4),
        discord.app_commands.Choice(name="7K", value=7)
    ]
)
async def recommend(ctx, keys: int = None):
    await ctx.defer()
    
    async with aiosqlite.connect(DATABASE_PATH) as db:
        async with db.execute("SELECT osu_id, osu_username FROM users WHERE discord_id=?", (ctx.author.id,)) as c:
            u_row = await c.fetchone()
    if not u_row: 
        return await ctx.send("Сначала привяжи профиль: `/setprofile`.")

    osu_user_id, osu_name = u_row
    u_info = await bot.osu.request(f"users/{osu_user_id}")
    mode = u_info.get('playmode', 'mania')
    
    # Запрашиваем топ-100, чтобы знать, что исключать
    top = await bot.osu.request(f"users/{osu_user_id}/scores/best?limit=100&mode={mode}")
    recent = await bot.osu.request(f"users/{osu_user_id}/scores/recent?include_fails=1&limit=25&mode={mode}")
    
    if not top: 
        return await ctx.send(f"Недостаточно данных в режиме {mode}.")

    # --- ЛОГИКА ФИЛЬТРАЦИИ ---
    # Собираем ID карт, где точность выше 96% (0.96 в API)
    excluded_ids = [str(s['beatmap']['id']) for s in top if s['accuracy'] >= 0.96]
    
    # Создаем строку для SQL: "NOT IN (123, 456, ...)"
    exclude_query = ""
    if excluded_ids:
        exclude_query = f"AND map_id NOT IN ({','.join(excluded_ids)})"
    # -------------------------

    def g(s, k): return s['beatmap'].get(k, 0)
    avg_top = sum(g(s, 'difficulty_rating') for s in top) / len(top)
    valid_recent = [g(s, 'difficulty_rating') for s in recent if 1.0 < g(s, 'difficulty_rating') < avg_top + 1.2]
    avg_rec = sum(valid_recent) / len(valid_recent) if valid_recent else avg_top

    target_sr = (avg_top * 0.7) + (avg_rec * 0.3)
    if target_sr > avg_top + 0.2:
        target_sr = avg_top + 0.15

    if keys is not None:
        target_keys = keys
    else:
        k_list = [int(g(s, 'cs')) for s in (recent or top) if g(s, 'cs') > 0]
        target_keys = max(set(k_list), key=k_list.count) if k_list else 4

    async with aiosqlite.connect(DATABASE_PATH) as db:
        sr_min, sr_max = target_sr - 0.3, target_sr + 0.2
        
        # Добавляем фильтр исключений в основной запрос
        query = f"SELECT * FROM maps WHERE mode = ? AND key_count = ? AND sr BETWEEN ? AND ? {exclude_query} ORDER BY RANDOM() LIMIT 5"
        params = (mode, target_keys, sr_min, sr_max)
            
        async with db.execute(query, params) as c:
            maps = await c.fetchall()

        if not maps:
            # Если ничего не нашли, пробуем расширить диапазон, но фильтр оставляем
            query_safe = f"SELECT * FROM maps WHERE mode = ? AND key_count = ? AND sr BETWEEN ? AND ? {exclude_query} ORDER BY RANDOM() LIMIT 5"
            async with db.execute(query_safe, (mode, target_keys, sr_min - 0.7, sr_max)) as c:
                maps = await c.fetchall()

    if not maps: 
        return await ctx.send(f"В базе не нашлось новых карт для тебя. Либо всё сыграно на 96%+, либо расширь диапазон.")

    # Сборка эмбеда
    rec_list = ""
    for m in maps:
        sr_val = float(m[3])
        max_pp = int((pow(sr_val, 2.2) * 1.1) * 10)
        total_notes = m[8] + m[9]
        nps = total_notes / m[10] if m[10] > 0 else 0
        pattern = get_math_pattern(m[8], m[9], m[10], m[6], m[7], mode)
        
        prefix = f"[{m[7]}K] "
        rec_list += f"**{prefix}[{m[2]} - {m[1]}](https://osu.ppy.sh/b/{m[0]})**\n"
        rec_list += f"▶ **Difficulty:** {get_sr_emoji(sr_val)} {sr_val:.2f}★ (**~{max_pp}PP**) ▶ **BPM:** {int(m[6])} ▶ **NPS:** {nps:.1f}\n"
        rec_list += f"▶ **Objects:** {total_notes} ▶ **Sliders:** {m[9]}\n"
        rec_list += f"▶ **Pattern:** *{pattern}*\n\n"

    embed = discord.Embed(
        title=f"Персональная подборка для {osu_name}", 
        description=f"Таргет: **{target_keys}K** | SR: **~{target_sr:.2f}★**\n*(Исключены карты с Acc > 96%)*\n\n{rec_list}", 
        color=0x2b2d31
    )
    if maps: embed.set_image(url=maps[0][5])
    await ctx.send(embed=embed)

@bot.hybrid_command(name="scrape_top")
@is_owner_or_admin()
async def scrape_top(ctx, username: str = None):
    """Парсит топ-100 игрока и сохраняет карты в базу данных для рекомендаций."""
    await ctx.defer()
    
    # 1. Определяем, чей топ парсить
    if not username:
        async with aiosqlite.connect(DATABASE_PATH) as db:
            async with db.execute("SELECT osu_username FROM users WHERE discord_id=?", (ctx.author.id,)) as c:
                row = await c.fetchone()
        if not row: return await ctx.send("Укажите ник или привяжите профиль через `/setprofile`.")
        target = row[0]
    else:
        target = username

    # 2. Получаем данные пользователя и его топ-100
    u_base = await bot.osu.request(f"users/{target}")
    if not u_base: return await ctx.send("Игрок не найден.")
    
    osu_id = u_base['id']
    mode = u_base.get('playmode', 'mania')
    
    scores = await bot.osu.request(f"users/{osu_id}/scores/best?limit=100&mode={mode}")
    if not scores: return await ctx.send(f"Не удалось получить топ-плеи для {target}.")

    # 3. Сохраняем карты в базу
    added_count = 0
    async with aiosqlite.connect(DATABASE_PATH) as db:
        for s in scores:
            bm = s['beatmap']
            bset = s['beatmapset']
            
            # Проверяем, нет ли уже этой карты в базе, чтобы не дублировать
            await db.execute("""
                INSERT INTO maps (map_id, title, artist, sr, mode, image_url, bpm, key_count, circles, sliders, length)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(map_id) DO UPDATE SET sr=excluded.sr, bpm=excluded.bpm
            """, (
                bm['id'], bset['title'], bset['artist'], bm['difficulty_rating'], s['mode'],
                bset['covers']['cover'], bm['bpm'], int(bm['cs']), 
                bm['count_circles'], bm['count_sliders'], bm['total_length']
            ))
            added_count += 1
        await db.commit()

    await ctx.send(f"✅ База данных обновлена! Обработано **{added_count}** карт из топа игрока **{target}**.")

@bot.command()
async def sync(ctx):
    await bot.tree.sync()
    await ctx.send(" Slash-команды синхронизированы!")

if __name__ == "__main__":
    bot.run(DISCORD_TOKEN)
