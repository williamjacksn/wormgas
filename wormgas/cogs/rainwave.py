import datetime as dt
import enum
import logging
import re
import time
import uuid
import zoneinfo

import discord.ext.commands
import discord.ext.tasks

import wormgas.wormgas

log = logging.getLogger(__name__)


def to_bool(argument: str | None) -> bool:
    if argument is None:
        return False
    else:
        return argument.lower() in ("1", "true", "yes", "on")


class RainwaveChannel(enum.Enum):
    game = 1
    rw = game
    oc = 2
    ocr = ocremix = oc
    cover = 3
    covers = mw = vw = cover
    bw = 4
    ch = chip = chiptune = bw
    all = 5
    omni = ow = all
    chill = 6
    cl = ambi = chill

    @property
    def channel_id(self) -> int:
        return self.value

    @property
    def long_name(self) -> str:
        return f"{self.short_name} channel"

    @property
    def short_name(self) -> str | None:
        return (None, "Game", "OCR", "Covers", "Chiptune", "All", "Chill")[
            int(self.value)
        ]

    @property
    def url(self) -> str:
        return (
            "https://rainwave.cc/"
            + ("", "game/", "ocremix/", "covers/", "chiptune/", "all/", "chill/")[
                int(self.value)
            ]
        )


class RainwaveCog(discord.ext.commands.Cog, name="Rainwave"):
    def __init__(self, bot: wormgas.wormgas.Wormgas) -> None:
        self.bot = bot
        self.nick_not_recognized = (
            "I do not recognize you. Use **!id add <id>** to link "
            "your Rainwave and Discord accounts."
        )
        self.missing_key = (
            "I do not have a key stored for you. Visit https://rainwave.cc/keys/ "
            "to get a key and tell me about it with **!key add <key>**."
        )
        self.not_tuned_in = (
            "You are not tuned in and you did not specify a valid channel code."
        )
        codes = [code for code in RainwaveChannel.__members__]
        chan_code_ls = "**, **".join(codes)
        self.channel_codes = f"Channel codes are **{chan_code_ls}**."
        self.check_special_events.start()

    async def _call(self, path: str, params: dict | None = None) -> dict:
        log.debug(f"_call {path} {params}")
        if params is None:
            params = {}
        base_url = "https://rainwave.cc/api4/"
        url = base_url + path.lstrip("/")
        headers = {"user-agent": str(uuid.uuid4())}
        async with self.bot.session.post(
            url, params=params, headers=headers
        ) as response:
            content = await response.text()
            log.debug(f"{response.status} {content}")
            if response.status == 200:
                return await response.json()
            log.critical(f"Response status for {url} is {response.status}")
            log.critical(await response.text())
        raise RuntimeError

    @staticmethod
    def artist_string(artists: list) -> str:
        return ", ".join([a.get("name") for a in artists])

    def song_string(self, song: dict, simple: bool = False) -> str:
        album = song.get("albums")[0].get("name")
        title = song.get("title")
        artists = self.artist_string(song.get("artists"))
        m = f"{album} // {title} // {artists}"

        if simple:
            return m

        url = song.get("url")
        if url is not None:
            m += f" [ {url} ]"

        vote_count = song.get("entry_votes", 0)
        vote_plural = "s"
        if int(vote_count) == 1:
            vote_plural = ""
        rating = song.get("rating")
        m += f" ({vote_count} vote{vote_plural}, rated {rating}"

        elec_request_username = song.get("elec_request_username")
        if elec_request_username is not None:
            m += f", requested by {elec_request_username}"

        m += ")"
        return m

    async def get_api_auth_for_user(self, user: discord.User) -> dict:
        return {
            "user_id": await self.get_id_for_user(user),
            "key": await self.get_key_for_user(user),
            "chan": await self.get_current_channel_for_user(user),
        }

    async def get_current_channel_for_name(self, name: str) -> RainwaveChannel | None:
        user_id = int(self.bot.db.config_get("rainwave:user_id"))
        key = self.bot.db.config_get("rainwave:key")
        d = await self.rw_user_search(user_id, key, name)
        chan_id = d.get("user").get("sid")
        if chan_id is None:
            return None
        return RainwaveChannel(int(chan_id))

    async def get_current_channel_for_user(
        self, user: discord.User
    ) -> RainwaveChannel | None:
        user_info = await self.rw_user_search_by_discord_user_id(str(user.id))
        user_sid = user_info.get("user", {}).get("sid")
        if user_sid:
            return RainwaveChannel(user_sid)
        if hasattr(user, "voice") and user.voice:
            vc_name = user.voice.channel.name
            if vc_name.lower() in RainwaveChannel.__members__:
                return RainwaveChannel[vc_name.lower()]

    async def get_id_for_name(self, username: str) -> int:
        rw_user_id = self.bot.db.config_get("rainwave:user_id")
        key = self.bot.db.config_get("rainwave:key")
        d = await self.rw_user_search(rw_user_id, key, username)
        return d.get("user").get("user_id")

    async def get_id_for_user(self, user: discord.User | discord.Member) -> int | None:
        user_id = str(user.id)
        user_info = await self.rw_user_search_by_discord_user_id(user_id)
        return (user_info.get("user") or {}).get("user_id")

    async def get_key_for_user(self, user: discord.User) -> str:
        return self.bot.db.rw_api_keys_get(user.id)

    async def rw_admin_list_producers_all(self, user_id: int, key: str) -> dict:
        params = {"user_id": user_id, "key": key}
        return await self._call("admin/list_producers_all", params=params)

    async def rw_clear_requests(self, user_id: int, key: str, sid: int) -> dict:
        params = {"user_id": user_id, "key": key, "sid": sid}
        return await self._call("clear_requests", params=params)

    async def rw_current_listeners(self, user_id: int, key: str, sid: int) -> dict:
        params = {"user_id": user_id, "key": key, "sid": sid}
        return await self._call("current_listeners", params=params)

    async def rw_info(self, sid: int) -> dict:
        params = {"sid": sid}
        return await self._call("info", params=params)

    async def rw_info_all(self) -> dict:
        params = {"sid": 1}
        return await self._call("info_all", params=params)

    async def rw_listener(self, user_id: int, key: str, listener_id: int) -> dict:
        params = {"user_id": user_id, "key": key, "id": listener_id}
        return await self._call("listener", params=params)

    async def rw_pause_request_queue(self, user_id: int, key: str, sid: int) -> dict:
        params = {"user_id": user_id, "key": key, "sid": sid}
        return await self._call("pause_request_queue", params=params)

    async def rw_request(self, user_id: int, key: str, sid: int, song_id: int) -> dict:
        params = {"user_id": user_id, "key": key, "sid": sid, "song_id": song_id}
        return await self._call("request", params=params)

    async def rw_request_favorited_songs(
        self, user_id: int, key: str, sid: int
    ) -> dict:
        params = {"user_id": user_id, "key": key, "sid": sid}
        return await self._call("request_favorited_songs", params=params)

    async def rw_request_unrated_songs(self, user_id: int, key: str, sid: int) -> dict:
        params = {"user_id": user_id, "key": key, "sid": sid}
        return await self._call("request_unrated_songs", params=params)

    async def rw_song(self, user_id: int, key: str, sid: int, song_id: int) -> dict:
        params = {"user_id": user_id, "key": key, "sid": sid, "id": song_id}
        return await self._call("song", params=params)

    async def rw_unpause_request_queue(self, user_id: int, key: str, sid: int) -> dict:
        params = {"user_id": user_id, "key": key, "sid": sid}
        return await self._call("unpause_request_queue", params=params)

    async def rw_user_search(self, user_id: int, key: str, username: str) -> dict:
        params = {"user_id": user_id, "key": key, "username": username}
        return await self._call("user_search", params=params)

    async def rw_user_search_by_discord_user_id(self, discord_user_id: str) -> dict:
        params = {
            "discord_user_id": discord_user_id,
        }
        return await self._call("user_search_by_discord_user_id", params=params)

    async def rw_vote(self, user_id: int, key: str, sid: int, entry_id: int) -> dict:
        params = {"user_id": user_id, "key": key, "sid": sid, "entry_id": entry_id}
        return await self._call("vote", params=params)

    async def rw_update_nickname(self, discord_user_id: int, nickname: str) -> dict:
        params = {
            "discord_user_id": discord_user_id,
            "nickname": nickname,
        }
        return await self._call("update_user_nickname_by_discord_id", params=params)

    async def rw_update_avatar(
        self, discord_user_id: int, avatar: discord.Asset
    ) -> dict:
        params = {
            "discord_user_id": discord_user_id,
            "avatar": avatar.url,
        }
        return await self._call("update_user_avatar_by_discord_id", params=params)

    async def rw_enable_perks(self, discord_users: list[discord.Member]) -> dict:
        params = {
            "discord_user_ids": ",".join([str(u.id) for u in discord_users]),
        }
        return await self._call("enable_perks_by_discord_ids", params=params)

    @staticmethod
    def build_event_dict(chan: RainwaveChannel, info: dict) -> dict:
        event_name = info["event_name"]
        event = {
            "chan_id": chan.channel_id,
            "chan_url": chan.url,
            "chan_short_name": chan.short_name,
            "name": f"{event_name} Power Hour",
        }
        event["text"] = "[{chan_short_name}] {name} on now!".format(**event)
        return event

    async def get_current_events(self) -> list:
        current_events = []
        d = await self.rw_info_all()
        for sid, info in d.get("all_stations_info", {}).items():
            if info["event_type"] == "OneUp":
                chan = RainwaveChannel(int(sid))
                event = self.build_event_dict(chan, info)
                current_events.append(event)
        return current_events

    async def get_future_events(self) -> list:
        log.debug("get_future_events")
        future_events = []
        user_id = self.bot.db.config_get("rainwave:user_id")
        key = self.bot.db.config_get("rainwave:key")
        d = await self.rw_admin_list_producers_all(user_id=int(user_id), key=key)
        for p in d.get("producers", []):
            p_type = p["type"]
            log.debug(f"get_future_events: found a producer of type {p_type}")
            if p_type == "OneUpProducer":
                chan = RainwaveChannel(p["sid"])
                e_name = p["name"]
                e_start = p["start"]
                log.info(f"get_future_events: {e_name} will start at {e_start}")
                tz_toronto = zoneinfo.ZoneInfo("America/Toronto")
                when = dt.datetime.fromtimestamp(e_start, tz_toronto)
                month = when.strftime("%b")
                w_time = when.strftime("%H:%M")
                e_text = (
                    f"[{chan.short_name}] {e_name} Power Hour: "
                    f"{month} {when.day} {w_time} {when.tzname()}"
                )
                future_events.append(e_text)
        return future_events

    async def ph_mention(self, channel: discord.TextChannel) -> None:
        utc = dt.datetime.now(dt.UTC)

        current_time_eu = utc.astimezone(zoneinfo.ZoneInfo("Europe/Paris"))
        if 8 <= current_time_eu.hour < 17:
            role_id = self.bot.db.config_get("discord:roles:notify:🇪🇺")
            if role_id:
                log.info("Mentioning EU power hour notifications role")
                await channel.send(f"<@&{role_id}>")

        current_time_na = utc.astimezone(zoneinfo.ZoneInfo("America/Chicago"))
        if 8 <= current_time_na.hour < 17:
            role_id = self.bot.db.config_get("discord:roles:notify:🎵")
            if role_id:
                log.info("Mentioning NA power hour notifications role")
                await channel.send(f"<@&{role_id}>")

    @discord.ext.tasks.loop(minutes=1)
    async def check_special_events(self) -> None:
        await self.bot.wait_until_ready()
        log.info("Checking for events ...")
        new_topic_head = "Welcome to Rainwave!"
        event_now = False
        events = await self.get_current_events()
        future_events = await self.get_future_events()
        if events:
            log.info("There is an event on now")
            event_now = True
            new_topic_head = " ".join([e["text"] for e in events])
        elif future_events:
            log.info("There is an upcoming event")
            new_topic_head = future_events[0]
            log.info(new_topic_head)
        for channel_id in self.bot.db.topic_control_list():
            log.info(f"Topic control is on for channel {channel_id}")
            channel = self.bot.get_channel(channel_id)
            channel_topic = channel.topic
            if channel_topic is None:
                channel_topic = ""
            topic_parts = channel_topic.split(" | ")
            if new_topic_head != topic_parts[0]:
                log.info("I need to update the topic")
                topic_parts[0] = new_topic_head
                channel = await channel.edit(topic=" | ".join(topic_parts))
                if event_now:
                    log.info("I also need to announce an event")
                    for e in events:
                        m = "{text} {chan_url}".format(**e)
                        await channel.send(m)
                        await self.ph_mention(channel)

    @discord.ext.commands.command()
    @discord.ext.commands.has_permissions(manage_channels=True)
    async def topic(
        self, ctx: discord.ext.commands.Context, on_off: str | None = None
    ) -> None:
        """Turn automatic topic control on or off."""
        if isinstance(ctx.channel, discord.TextChannel):
            topic_control_list = self.bot.db.topic_control_list()
            if ctx.channel.id in topic_control_list:
                self.bot.db.topic_control_delete(str(ctx.channel.id))
            if to_bool(on_off):
                self.bot.db.topic_control_insert(str(ctx.channel.id))
                await ctx.author.send(f"Topic control is ON for {ctx.channel.mention}")
            else:
                await ctx.author.send(f"Topic control is OFF for {ctx.channel.mention}")

    @discord.ext.commands.group()
    async def key(self, ctx: discord.ext.commands.Context) -> None:
        """Manage your Rainwave key"""

    @key.command(name="add")
    async def key_add(
        self, ctx: discord.ext.commands.Context, rainwave_key: str
    ) -> None:
        """Add your Rainwave key to your Discord account."""

        self.bot.db.command_log_insert(
            ctx.author.id, ctx.command.qualified_name, ctx.message.content
        )

        self.bot.db.rw_api_keys_set(ctx.author.id, rainwave_key)
        await ctx.author.send(
            f"I assigned the key {rainwave_key} to {ctx.author.mention}."
        )

    @key.command(name="drop")
    async def key_drop(self, ctx: discord.ext.commands.Context) -> None:
        """Drop your Rainwave key from your Discord account."""

        self.bot.db.command_log_insert(
            ctx.author.id, ctx.command.qualified_name, ctx.message.content
        )

        self.bot.db.rw_api_keys_delete(ctx.author.id)
        await ctx.author.send(f"I dropped the key for {ctx.author.mention}")

    @key.command(name="show")
    async def key_show(self, ctx: discord.ext.commands.Context) -> None:
        """See the Rainwave key associated with your Discord account."""

        self.bot.db.command_log_insert(
            ctx.author.id, ctx.command.qualified_name, ctx.message.content
        )

        rw_api_key = self.bot.db.rw_api_keys_get(ctx.author.id)
        if rw_api_key:
            await ctx.author.send(f"The key for {ctx.author.mention} is {rw_api_key}.")
        else:
            await ctx.author.send(f"I do not have a key for {ctx.author.mention}")

    @discord.ext.commands.command()
    async def lstats(self, ctx: discord.ext.commands.Context) -> None:
        """See information about current Rainwave radio listeners."""

        self.bot.db.command_log_insert(
            ctx.author.id, ctx.command.qualified_name, ctx.message.content
        )

        m = "Registered listeners: "
        total = 0
        user_id = self.bot.db.config_get("rainwave:user_id")
        key = self.bot.db.config_get("rainwave:key")
        for chan in RainwaveChannel:
            d = await self.rw_current_listeners(user_id, key, chan.channel_id)
            count = len(d.get("current_listeners"))
            m += f"{chan.long_name} = {count}, "
            total += count
        m += f"Total = {total}"
        await ctx.send(m)

    @staticmethod
    def build_embed(song: dict) -> discord.Embed:
        channel = RainwaveChannel(song["sid"])
        album_name = song["albums"][0]["name"]
        album_id = song["albums"][0]["id"]
        album_url = channel.url + f"#!/album/{album_id}"
        artist_links = []
        for artist in song["artists"]:
            artist_name = artist["name"]
            artist_id = artist["id"]
            artist_links.append(f"[{artist_name}]({channel.url}#!/artist/{artist_id})")
        artists = ", ".join(artist_links)
        description = f"from [{album_name}]({album_url})\nby {artists}"
        embed = discord.Embed(
            title=song["title"],
            colour=discord.Colour(0xF7941E),
            description=description,
        )
        album_art = song["albums"][0]["art"]
        if album_art:
            embed.set_thumbnail(url=f"https://rainwave.cc{album_art}_320.jpg")
        embed.set_author(name=channel.long_name, url=channel.url)
        return embed

    @staticmethod
    def build_embed_ustats(user: dict) -> discord.Embed:
        user_name = user.get("name")
        user_id = user.get("user_id")
        user_url = f"https://rainwave.cc/#!/listener/{user_id}"
        user_colour = int(user.get("colour"), 16)
        embed = discord.Embed(
            title=user_name,
            url=user_url,
            description="Rainwave user stats",
            colour=user_colour,
        )
        user_avatar = user.get("avatar")
        embed.set_thumbnail(url=f"https://rainwave.cc{user_avatar}")
        embed.add_field(
            name="Game",
            value=f"{user.get('rating_completion').get('1')}% rated",
            inline=True,
        )
        embed.add_field(
            name="Chiptune",
            value=f"{user.get('rating_completion').get('4')}% rated",
            inline=True,
        )
        embed.add_field(
            name="OC ReMix",
            value=f"{user.get('rating_completion').get('2')}% rated",
            inline=True,
        )
        embed.add_field(
            name="Covers",
            value=f"{user.get('rating_completion').get('3')}% rated",
            inline=True,
        )
        return embed

    @discord.ext.commands.command(
        aliases=["nx"] + [f"nx{ch}" for ch in RainwaveChannel.__members__]
    )
    async def next(
        self, ctx: discord.ext.commands.Context, channel: str | None = None
    ) -> None:
        """See what will play next on the radio.

        Use "!next [<channel>]" to show what is up next on the radio.
        Short version is "!nx[<channel>]".
        Leave off <channel> to auto-detect the channel you are tuned to."""

        self.bot.db.command_log_insert(
            ctx.author.id, ctx.command.qualified_name, ctx.message.content
        )

        cmd = ctx.invoked_with
        chan = None
        idx = 0

        if cmd in ["nxgame", "nxrw"]:
            chan = RainwaveChannel.game
        elif cmd in ["nxoc", "nxocr", "nxocremix"]:
            chan = RainwaveChannel.ocr
        elif cmd in ["nxcover", "nxcovers", "nxmw", "nxvw"]:
            chan = RainwaveChannel.covers
        elif cmd in ["nxbw", "nxch", "nxchip", "nxchiptune"]:
            chan = RainwaveChannel.chip
        elif cmd in ["nxall", "nxomni", "nxow"]:
            chan = RainwaveChannel.all
        elif cmd in ["nxchill", "nxcl", "nxambi"]:
            chan = RainwaveChannel.chill
        elif cmd in ["next", "nx"]:
            if channel and channel.lower() in RainwaveChannel.__members__:
                chan = RainwaveChannel[channel.lower()]
            if chan is None:
                chan = await self.get_current_channel_for_user(ctx.author)
            if chan is None:
                await ctx.author.send(self.not_tuned_in)
                return

        m = f"Next up on the {chan.long_name}"
        d = await self.rw_info(chan.channel_id)
        event = d.get("sched_next")[idx]
        sched_id = int(event.get("id"))
        sched_type = event.get("type")
        sched_name = event.get("name")
        if sched_type == "OneUp":
            m += f" ({sched_name} Power Hour):"
            song = event.get("songs")[0]
            m += f" {self.song_string(song)}"
        elif sched_type == "Election":
            if sched_name:
                m += f" ({sched_name})"
            m += ":"
            for i, s in enumerate(event.get("songs"), start=1):
                song_string = self.song_string(s, simple=True)
                m += f" **[{i}]** {song_string}"
                req = s.get("elec_request_username")
                if req:
                    m += f" (requested by {req})"

        if ctx.guild:
            config_id = f"rainwave:nx:{chan.channel_id}:{idx}"
            if sched_id == (self.bot.db.config_get(config_id) or 0):
                c = (
                    f"You can only use **{cmd}** in "
                    f"{ctx.channel.mention} once per song."
                )
                await ctx.author.send(c)
                await ctx.author.send(m)
            else:
                self.bot.db.config_set(config_id, sched_id)
                await ctx.send(m)
        else:
            await ctx.send(m)

    @discord.ext.commands.command(
        aliases=["np"] + [f"np{ch}" for ch in RainwaveChannel.__members__]
    )
    async def nowplaying(
        self, ctx: discord.ext.commands.Context, channel: str | None = None
    ) -> None:
        """See what is now playing on the radio.

        Use "!nowplaying [<channel>]" to show what is now playing on the radio.
        Short version is "!np[<channel>]".
        Leave off <channel> to auto-detect the channel you are tuned to."""

        self.bot.db.command_log_insert(
            ctx.author.id, ctx.command.qualified_name, ctx.message.content
        )

        async with ctx.typing():
            cmd = ctx.invoked_with
            chan = None

            if cmd in ["npgame", "nprw"]:
                chan = RainwaveChannel.game
            elif cmd in ["npoc", "npocr", "npocremix"]:
                chan = RainwaveChannel.ocr
            elif cmd in ["npcover", "npcovers", "npmw", "npvw"]:
                chan = RainwaveChannel.cover
            elif cmd in ["npbw", "npch", "npchip", "npchiptune"]:
                chan = RainwaveChannel.chip
            elif cmd in ["npall", "npomni", "npow"]:
                chan = RainwaveChannel.all
            elif cmd in ["npchill", "npcl", "npambi"]:
                chan = RainwaveChannel.chill
            elif cmd in ["nowplaying", "np"]:
                if channel and channel.lower() in RainwaveChannel.__members__:
                    chan = RainwaveChannel[channel.lower()]
                if chan is None:
                    chan = await self.get_current_channel_for_user(ctx.author)
                if chan is None:
                    await ctx.author.send(self.not_tuned_in)
                    return

            m = f"Now playing on the {chan.long_name}"
            d = await self.rw_info(chan.channel_id)
            event = d.get("sched_current")
            sched_id = int(event.get("id"))
            sched_type = event.get("type")
            sched_name = event.get("name")
            if sched_type == "Election" and sched_name:
                m += f" ({sched_name})"
            elif sched_type == "OneUp":
                m += f" ({sched_name} Power Hour)"
            song = event.get("songs")[0]
            embed = self.build_embed(song)
            m += f": {self.song_string(song)}"

            if ctx.guild:
                config_last: str = (
                    self.bot.db.config_get(f"rainwave:np:{chan.channel_id}") or "0"
                )
                last: int = int(config_last) or 0
                if sched_id == last:
                    c = (
                        f"You can only use **{cmd}** in "
                        f"{ctx.channel.mention} once per song."
                    )
                    await ctx.author.send(c)
                    await ctx.author.send(m, embed=embed)
                else:
                    self.bot.db.config_set(
                        f"rainwave:np:{chan.channel_id}", str(sched_id)
                    )
                    await ctx.send(m, embed=embed)
            else:
                await ctx.send(m, embed=embed)

    @discord.ext.commands.command(
        aliases=["pp"] + [f"pp{ch}" for ch in RainwaveChannel.__members__]
    )
    async def prevplayed(
        self, ctx: discord.ext.commands.Context, *, args: str | None = None
    ) -> None:
        """Show what was previously playing on the radio.

        Use "!prevplayed [<channel>] [<index>]" to show what was previously playing on
        the radio.
        Short version is "!pp[<channel>] [<index>]".
        Leave off <channel> to auto-detect the channel you are tuned to.
        <index> should be a number from 0 to 4 (default 0). The higher the number, the
        further back in time you go."""

        self.bot.db.command_log_insert(
            ctx.author.id, ctx.command.qualified_name, ctx.message.content
        )

        async with ctx.typing():
            cmd = ctx.invoked_with
            if args is None:
                args = ""
            tokens = args.split()

            chan = None
            idx = 0

            if cmd in ["ppgame", "pprw"]:
                chan = RainwaveChannel.game
            elif cmd in ["ppoc", "ppocr", "ppocremix"]:
                chan = RainwaveChannel.ocr
            elif cmd in ["ppcover", "ppcovers", "ppmw", "ppvw"]:
                chan = RainwaveChannel.cover
            elif cmd in ["ppbw", "ppch", "ppchip", "ppchiptune"]:
                chan = RainwaveChannel.chip
            elif cmd in ["ppall", "ppomni", "ppow"]:
                chan = RainwaveChannel.all
            elif cmd in ["ppchill", "ppcl", "ppambi"]:
                chan = RainwaveChannel.chill

            if (
                chan
                and chan in RainwaveChannel
                and len(tokens) > 0
                and tokens[0].isdigit()
                and int(tokens[0]) in range(5)
            ):
                idx = int(tokens[0])

            if cmd in ["prevplayed", "pp"]:
                if len(tokens) > 0:
                    if tokens[0].isdigit() and int(tokens[0]) in range(5):
                        idx = int(tokens[0])
                    else:
                        if tokens[0].lower() in RainwaveChannel.__members__:
                            chan = RainwaveChannel[tokens[0].lower()]
                        if (
                            len(tokens) > 1
                            and tokens[1].isdigit()
                            and int(tokens[1]) in range(5)
                        ):
                            idx = int(tokens[1])
                if chan is None:
                    chan = await self.get_current_channel_for_user(ctx.author)
                if chan is None:
                    await ctx.author.send(self.not_tuned_in)
                    return

            m = f"Previously on the {chan.long_name}"
            d = await self.rw_info(chan.channel_id)
            event = d.get("sched_history")[idx]
            sched_id = int(event.get("id"))
            sched_type = event.get("type")
            sched_name = event.get("name")
            if sched_type == "Election" and sched_name:
                m += f" ({sched_name})"
            elif sched_type == "OneUp":
                m += f" ({sched_name} Power Hour)"
            song = event.get("songs")[0]
            embed = self.build_embed(song)
            m += f": {self.song_string(song)}"

            if ctx.guild:
                config_key = f"rainwave:pp:{chan.channel_id}:{idx}"
                last = self.bot.db.config_get(config_key) or 0
                if sched_id == last:
                    await ctx.author.send(
                        f"You can only use {cmd} in {ctx.channel.mention} "
                        f"once per song."
                    )
                    await ctx.author.send(m, embed=embed)
                else:
                    self.bot.db.config_set(config_key, sched_id)
                    await ctx.send(m, embed=embed)
            else:
                await ctx.send(m, embed=embed)

    @discord.ext.commands.command(aliases=["rq"])
    async def request(
        self, ctx: discord.ext.commands.Context, *, args: str | None = None
    ) -> None:
        """Manage your Rainwave request queue.

        Use "!rq <song_id>" to add a song to your request queue.
        Use "!rq unrated" to fill your request queue with unrated songs.
        Use "!rq fav" to add favourite songs to your request queue.
        Use "!rq pause" to pause your request queue.
        Use "!rq resume" to resume your request queue.
        Use "!rq clear" to remove all songs from your request queue."""

        self.bot.db.command_log_insert(
            ctx.author.id, ctx.command.qualified_name, ctx.message.content
        )

        if args is None:
            args = ""
        tokens = args.split()

        if len(tokens) < 1:
            await ctx.author.send("Command not complete.")
            return

        auth = await self.get_api_auth_for_user(ctx.author)
        if auth.get("user_id") is None:
            await ctx.author.send(self.nick_not_recognized)
            return
        if auth.get("key") is None:
            await ctx.author.send(self.missing_key)
            return
        if auth.get("chan") is None:
            await ctx.author.send("You must be tuned in to request.")
            return

        if tokens[0].isdigit():
            song_id = int(tokens[0])
            user_id = auth.get("user_id")
            key = auth.get("key")
            chan_id = auth.get("chan").channel_id
            d = await self.rw_song(user_id, key, chan_id, song_id)
            song = d.get("song")
            song_str = self.song_string(song, simple=True)
            await ctx.author.send(f"Attempting request: {song_str}")
            d = await self.rw_request(user_id, key, chan_id, song_id)
            await ctx.author.send(d.get("request_result").get("text"))

        elif tokens[0] == "unrated":
            user_id = auth.get("user_id")
            key = auth.get("key")
            chan_id = auth.get("chan").channel_id
            d = await self.rw_request_unrated_songs(user_id, key, chan_id)
            await ctx.author.send(d.get("request_unrated_songs_result").get("text"))

        elif tokens[0] == "fav":
            user_id = auth.get("user_id")
            key = auth.get("key")
            chan_id = auth.get("chan").channel_id
            d = await self.rw_request_favorited_songs(user_id, key, chan_id)
            await ctx.author.send(d.get("request_favorited_songs_result").get("text"))

        elif tokens[0] == "clear":
            user_id = auth.get("user_id")
            key = auth.get("key")
            chan_id = auth.get("chan").channel_id
            await self.rw_clear_requests(user_id, key, chan_id)
            await ctx.author.send("Request queue cleared.")

        elif tokens[0] == "pause":
            user_id = auth.get("user_id")
            key = auth.get("key")
            chan_id = auth.get("chan").channel_id
            d = await self.rw_pause_request_queue(user_id, key, chan_id)
            await ctx.author.send(d.get("pause_request_queue_result").get("text"))

        elif tokens[0] == "resume":
            user_id = auth.get("user_id")
            key = auth.get("key")
            chan_id = auth.get("chan").channel_id
            d = await self.rw_unpause_request_queue(user_id, key, chan_id)
            await ctx.author.send(d.get("unpause_request_queue_result").get("text"))

    @discord.ext.commands.command()
    async def ustats(
        self, ctx: discord.ext.commands.Context, *, username: str | None = None
    ) -> None:
        """See some statistics about a Rainwave user.

        Use "!ustats [<username>]" to see some statistics about a Rainwave user.
        Leave off <username> to see your own stats."""

        self.bot.db.command_log_insert(
            ctx.author.id, ctx.command.qualified_name, ctx.message.content
        )

        async with ctx.typing():
            log.info(f"username: {username!r}")

            if username is None:
                listener_id = await self.get_id_for_user(ctx.author)
                if listener_id is None:
                    await ctx.author.send(
                        "Use **!id add <id>** to connect your "
                        "Rainwave and Discord accounts."
                    )
                    return
            elif (
                username.startswith("<@")
                and username.endswith(">")
                and username[2:-1].isdigit()
            ):
                member = discord.utils.get(ctx.guild.members, id=int(username[2:-1]))
                username = member.display_name
                listener_id = await self.get_id_for_user(member)
            else:
                listener_id = await self.get_id_for_name(username)

            if listener_id is None:
                await ctx.author.send(f"{username} is not a valid Rainwave user.")
                return

            user_id = self.bot.db.config_get("rainwave:user_id")
            key = self.bot.db.config_get("rainwave:key")
            d = await self.rw_listener(user_id, key, listener_id)
            embed = self.build_embed_ustats(d.get("listener"))

            user_name = d.get("listener").get("name")
            current_channel = await self.get_current_channel_for_name(user_name)
            if current_channel:
                embed.set_footer(
                    text=f"Currently listening to the {current_channel.long_name}"
                )

            if not ctx.guild:
                await ctx.send(embed=embed)
                return

            now = int(time.time())
            last = int(self.bot.db.config_get("rainwave:ustats:last") or 0)
            wait = int(self.bot.db.config_get("rainwave:ustats:wait") or 0)
            if last < now - wait:
                await ctx.send(embed=embed)
                self.bot.db.config_set("rainwave:ustats:last", now)
            else:
                await ctx.author.send(embed=embed)
                remaining = last + wait - now
                cmd = ctx.invoked_with
                m = (
                    f"I am cooling down. You cannot use **{cmd}** in "
                    f"{ctx.channel.mention} for another {remaining} seconds."
                )
                await ctx.author.send(m)

    @discord.ext.commands.command(aliases=["vt"])
    async def vote(self, ctx: discord.ext.commands.Context, candidate: int) -> None:
        """Vote in the current election.

        Use "!vote <candidate>" to vote in the current election.
        Find the <candidate> (usually a number from 1 to 3) with "!next"."""

        self.bot.db.command_log_insert(
            ctx.author.id, ctx.command.qualified_name, ctx.message.content
        )

        auth = await self.get_api_auth_for_user(ctx.author)
        if auth.get("user_id") is None:
            await ctx.author.send(self.nick_not_recognized)
            return
        if auth.get("key") is None:
            await ctx.author.send(self.missing_key)
            return
        if auth.get("chan") is None:
            await ctx.author.send("You must be tuned in to vote.")
            return

        chan = auth.get("chan")
        d = await self.rw_info(chan.channel_id)
        event = d.get("sched_next")[0]
        sched_type = event.get("type")

        if sched_type == "OneUp":
            await ctx.author.send("You cannot vote during a Power Hour.")
            return

        if candidate < 1 or candidate > len(event.get("songs")):
            await ctx.author.send(f"{candidate} is not a valid voting option")
            return

        song = event.get("songs")[candidate - 1]
        elec_entry_id = song.get("entry_id")
        user_id = auth.get("user_id")
        key = auth.get("key")
        d = await self.rw_vote(user_id, key, chan.channel_id, elec_entry_id)
        if d.get("vote_result").get("success"):
            song_string = self.song_string(song, simple=True)
            await ctx.author.send(f"You successfully voted for {song_string}")
        else:
            await ctx.author.send("Your attempt to vote was not successful.")

    @discord.ext.commands.command()
    async def wrapped(
        self, ctx: discord.ext.commands.Context, *, year: str | None = None
    ) -> None:
        """Get your Rainwave Wrapped link by direct message.

        Use "!wrapped" for the current year or "!wrapped 2025" for a specific year."""

        self.bot.db.command_log_insert(
            ctx.author.id, ctx.command.qualified_name, ctx.message.content
        )

        if year is None:
            year = str(dt.datetime.now(dt.UTC).year)
        elif not re.fullmatch(r"[0-9]{4}", year):
            await ctx.author.send(
                "Use **!wrapped** or specify a year like **!wrapped 2025**."
            )
            return

        listener_id = await self.get_id_for_user(ctx.author)
        if listener_id is None:
            await ctx.author.send(
                "I couldn't find a Rainwave account linked to your Discord account."
            )
            return

        await ctx.author.send(
            f"https://library.rainwave.cc/wrapped/{listener_id}/{year}"
        )

    @discord.ext.commands.Cog.listener()
    async def on_member_update(
        self, before: discord.Member, after: discord.Member
    ) -> None:
        donor_role_id = self.bot.db.config_get("discord:roles:donor")
        patron_role_id = self.bot.db.config_get("discord:roles:patron")
        if donor_role_id is not None and patron_role_id is not None:
            donor_role = before.guild.get_role(int(donor_role_id))
            patron_role = before.guild.get_role(int(patron_role_id))
            is_donor = donor_role in after.roles
            is_patron = patron_role in after.roles
            if is_donor or is_patron:
                log.info(f"Enabling perks for {after.display_name!r}")
                log.info(await self.rw_enable_perks([after]))
                if not is_donor:
                    await after.add_roles(donor_role)
        if before.display_name != after.display_name:
            log.info(
                f"{before.display_name!r} ({before.id}) "
                f"changed display_name to {after.display_name!r}"
            )
            await self.rw_update_nickname(after.id, after.display_name)

    @discord.ext.commands.Cog.listener()
    async def on_user_update(self, before: discord.User, after: discord.User) -> None:
        if before.display_avatar != after.display_avatar:
            log.info(
                f"{after.display_name!r} ({after.id}) "
                f"changed avatar to {after.display_avatar}"
            )
            await self.rw_update_avatar(after.id, after.display_avatar)

    async def _sync_donors(self, guild: discord.Guild) -> None:
        donor_role_id = self.bot.db.config_get("discord:roles:donor")
        patron_role_id = self.bot.db.config_get("discord:roles:patron")
        if donor_role_id is not None and patron_role_id is not None:
            donor_role = guild.get_role(int(donor_role_id))
            await self.rw_enable_perks(donor_role.members)
            patron_role = guild.get_role(int(patron_role_id))
            for patron_member in patron_role.members:
                if donor_role not in patron_member.roles:
                    await patron_member.add_roles(donor_role)

    @discord.ext.commands.command()
    @discord.ext.commands.is_owner()
    async def sync_donors(self, ctx: discord.ext.commands.Context) -> None:
        """Sync donor status between Rainwave and Discord"""

        self.bot.db.command_log_insert(
            ctx.author.id, ctx.command.qualified_name, ctx.message.content
        )

        for guild in self.bot.guilds:
            await self._sync_donors(guild)

    @discord.ext.commands.Cog.listener()
    async def on_ready(self) -> None:
        if self.bot.db.config_get("rainwave:sync_donor_role_on_ready") == "1":
            for guild in self.bot.guilds:
                log.info(f"Syncing donors for guild {guild.id}")
                await self._sync_donors(guild)

    async def cog_unload(self) -> None:
        self.check_special_events.cancel()


async def setup(bot: wormgas.wormgas.Wormgas) -> None:
    await bot.add_cog(RainwaveCog(bot))
