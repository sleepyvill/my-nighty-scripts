@nightyScript(
    name="Last.fm Rich Presence",
    author="nullified",
    description="Show your currently playing Last.fm track as Discord Rich Presence.",
    usage="<p>lastfm <subcommand> [args]"
)
def lastfm_rpc_script():
    """
    LAST.FM RICH PRESENCE
    ---------------------

    Polls the Last.fm API and mirrors the currently playing track into the
    selfbot's Discord activity (Listening to <track> / by <artist>).

    COMMANDS:
    <p>lastfm start                     - Start the presence loop
    <p>lastfm stop                      - Stop and clear the presence
    <p>lastfm status                    - Show current state
    <p>lastfm now                       - Show what Last.fm reports now
    <p>lastfm setuser <username>        - Set your Last.fm username
    <p>lastfm setkey <api_key>          - Set your Last.fm API key
    <p>lastfm setappid <application_id> - Set Discord application id (enables album art)
    <p>lastfm setinterval <seconds>     - Polling interval (min 2s, default 3s)
    <p>lastfm help                      - Show help

    EXAMPLES:
    <p>lastfm setuser rj
    <p>lastfm setkey 0123456789abcdef0123456789abcdef
    <p>lastfm setappid 1234567890123456789
    <p>lastfm start

    NOTES:
    - Get a Last.fm API key at https://www.last.fm/api/account/create
    - To render album art, create a free Discord application at
      https://discord.com/developers/applications and paste its Application ID
      with `<p>lastfm setappid <id>`. Without this, Discord will not display
      external images because they must be proxied through an application.
    - Track duration is fetched from Last.fm's `track.getInfo`, enabling the
      "0:30 / 3:43" elapsed bar in Discord.
    - Uses aiohttp (async, no blocking).
    - If previously started, the loop auto-resumes on script load.
    - A custom tab "Last.fm RPC" is registered for GUI configuration.
    """
    import asyncio
    import aiohttp
    import time

    SCRIPT_NAME = "LastfmRPC"
    LASTFM_URL = "https://ws.audioscrobbler.com/2.0/"
    EMPTY = "​"  # zero-width space: passes non-empty validation, renders invisible
    LYRICS_MIRRORS = [
        "https://lyricsplus.binimum.org/v2/lyrics/get",
        "https://lyricsplus.atomix.one/v2/lyrics/get",
        "https://lyrics-plus-backend.vercel.app/v2/lyrics/get",
        "https://lyricsplus.prjktla.my.id/v2/lyrics/get",
    ]

    defaults = {
        "lastfm_username": "",
        "lastfm_api_key": "",
        "lastfm_application_id": "",
        "lastfm_update_interval": 3,
        "lastfm_lyrics_offset": 0.0,
        "lastfm_enabled": False,
    }
    for k, v in defaults.items():
        if getConfigData().get(k) is None:
            updateConfigData(k, v)

    MIN_INTERVAL = 2

    state = {
        "task": None,
        "lyrics_task": None,
        "last_key": None,
        "start_ts": 0,
        "duration_ms": 0,
        "asset_cache": {},
        "duration_cache": {},
        "lyrics_cache": {},
        "lyrics": [],
        "lyrics_key": None,
        "lyrics_fetching": False,
        "ui": {},
    }

    def log(msg, level="INFO"):
        print(f"[{SCRIPT_NAME}] {msg}", type_=level)

    async def fetch_now_playing():
        username = (getConfigData().get("lastfm_username") or "").strip()
        api_key = (getConfigData().get("lastfm_api_key") or "").strip()
        if not username or not api_key:
            return None

        params = {
            "method": "user.getrecenttracks",
            "user": username,
            "api_key": api_key,
            "format": "json",
            "limit": 1,
        }
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(LASTFM_URL, params=params, timeout=10) as resp:
                    if resp.status != 200:
                        log(f"Last.fm HTTP {resp.status}", "ERROR")
                        return None
                    data = await resp.json()
        except asyncio.TimeoutError:
            log("Last.fm request timed out.", "ERROR")
            return None
        except Exception as e:
            log(f"Error fetching Last.fm: {e}", "ERROR")
            return None

        try:
            tracks = (data.get("recenttracks") or {}).get("track") or []
            if isinstance(tracks, dict):
                tracks = [tracks]
            if not tracks:
                return None
            track = tracks[0]
            attr = track.get("@attr") or {}
            if attr.get("nowplaying") != "true":
                return None

            name = (track.get("name") or "").strip()
            artist = ((track.get("artist") or {}).get("#text") or "").strip()
            album = ((track.get("album") or {}).get("#text") or "").strip()
            url = track.get("url") or ""

            image_url = ""
            for img in track.get("image") or []:
                if img.get("size") == "extralarge":
                    image_url = img.get("#text") or ""
                    break
            if not image_url:
                imgs = track.get("image") or []
                if imgs:
                    image_url = imgs[-1].get("#text") or ""

            mbid = track.get("mbid") or ""
            return {
                "name": name or "Unknown",
                "artist": artist,
                "album": album,
                "image": image_url,
                "url": url,
                "mbid": mbid,
            }
        except Exception as e:
            log(f"Error parsing Last.fm response: {e}", "ERROR")
            return None

    async def fetch_track_duration(track):
        """Return duration in milliseconds (0 if unknown)."""
        cache_key = track.get("mbid") or f"{track['artist']}|{track['name']}"
        cached = state["duration_cache"].get(cache_key)
        if cached is not None:
            return cached

        api_key = (getConfigData().get("lastfm_api_key") or "").strip()
        if not api_key:
            return 0

        params = {
            "method": "track.getInfo",
            "api_key": api_key,
            "format": "json",
            "autocorrect": "1",
        }
        if track.get("mbid"):
            params["mbid"] = track["mbid"]
        else:
            if not track.get("artist") or not track.get("name"):
                return 0
            params["artist"] = track["artist"]
            params["track"] = track["name"]

        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(LASTFM_URL, params=params, timeout=10) as resp:
                    if resp.status != 200:
                        return 0
                    data = await resp.json()
        except Exception as e:
            log(f"track.getInfo error: {e}", "ERROR")
            return 0

        try:
            duration_ms = int((data.get("track") or {}).get("duration") or 0)
        except (TypeError, ValueError):
            duration_ms = 0

        state["duration_cache"][cache_key] = duration_ms
        return duration_ms

    async def proxy_external_image(image_url):
        """
        Upload an external image URL to Discord's application-asset proxy so it
        renders in Rich Presence. Returns an `mp:...` key or None on failure.
        Requires a Discord application id to be configured.
        """
        if not image_url:
            return None
        cached = state["asset_cache"].get(image_url)
        if cached:
            return cached

        app_id = (getConfigData().get("lastfm_application_id") or "").strip()
        if not app_id or not app_id.isdigit():
            return None

        try:
            route = discord.http.Route(
                "POST",
                "/applications/{application_id}/external-assets",
                application_id=app_id,
            )
            resp = await bot.http.request(route, json={"urls": [image_url]})
        except Exception as e:
            log(f"External asset upload failed: {e}", "ERROR")
            return None

        try:
            if isinstance(resp, list) and resp:
                path = resp[0].get("external_asset_path")
                if path:
                    key = f"mp:{path}"
                    state["asset_cache"][image_url] = key
                    return key
        except Exception as e:
            log(f"Unexpected external-assets response: {e}", "ERROR")
        return None

    async def fetch_lyrics(artist, title, duration_s):
        if not artist or not title:
            return None
        params = {
            "artist": artist,
            "title": title,
            "duration": int(duration_s) if duration_s else 0,
            "source": "apple,lyricsplus,musixmatch,spotify",
        }
        for url in LYRICS_MIRRORS:
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.get(url, params=params, timeout=10) as resp:
                        if resp.status == 200:
                            return await resp.json()
            except Exception:
                continue
        return None

    def parse_lyrics(data):
        if not data or not isinstance(data, dict):
            return []
        raw = data.get("lyrics")
        if not raw or not isinstance(raw, list):
            return []
        parsed = []
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            content = entry.get("text") or entry.get("words") or entry.get("line") or ""
            if isinstance(content, list):
                content = "".join(
                    str(w.get("word") or w.get("w") or w.get("text") or "")
                    for w in content
                    if isinstance(w, dict)
                )
            try:
                time_ms = int(entry.get("time", 0) or 0)
            except (TypeError, ValueError):
                time_ms = 0
            text = str(content).strip()
            parsed.append({"time": time_ms, "text": text})
        parsed.sort(key=lambda x: x["time"])
        return parsed

    async def refresh_lyrics_for(track, duration_ms):
        if not track:
            state["lyrics"] = []
            state["lyrics_key"] = None
            return
        key = f"{track['artist']}|{track['name']}"
        cached = state["lyrics_cache"].get(key)
        if cached is not None:
            state["lyrics"] = cached
            state["lyrics_key"] = key
            return
        state["lyrics_fetching"] = True
        try:
            _set_lyrics_placeholder("fetching lyrics…")
            data = await fetch_lyrics(
                track["artist"], track["name"], (duration_ms or 0) // 1000
            )
            lines = parse_lyrics(data)
            state["lyrics_cache"][key] = lines
            state["lyrics"] = lines
            state["lyrics_key"] = key
            if not lines:
                _set_lyrics_placeholder("no synced lyrics found")
        except Exception as e:
            log(f"Lyrics fetch error: {e}", "ERROR")
            state["lyrics"] = []
            state["lyrics_key"] = key
            _set_lyrics_placeholder("lyrics unavailable")
        finally:
            state["lyrics_fetching"] = False

    def _set_lyrics_placeholder(msg):
        ui = state["ui"]
        if not ui.get("lyric_current"):
            return
        ui["lyric_prev2"].content = EMPTY
        ui["lyric_prev"].content = EMPTY
        ui["lyric_current"].content = msg or "—"
        ui["lyric_next"].content = EMPTY
        ui["lyric_next2"].content = EMPTY

    def _find_lyric_index(lines, pos_ms):
        lo, hi = 0, len(lines) - 1
        idx = -1
        while lo <= hi:
            mid = (lo + hi) // 2
            if lines[mid]["time"] <= pos_ms:
                idx = mid
                lo = mid + 1
            else:
                hi = mid - 1
        return idx

    def _render_lyrics():
        ui = state["ui"]
        if not ui.get("lyric_current"):
            return

        lines = state["lyrics"]
        if not lines:
            if not state["lyrics_fetching"] and not state["last_key"]:
                _set_lyrics_placeholder("—")
            return

        if not state["start_ts"]:
            _set_lyrics_placeholder("—")
            return

        try:
            offset = float(getConfigData().get("lastfm_lyrics_offset", 0) or 0)
        except (TypeError, ValueError):
            offset = 0.0
        pos_ms = int((time.time() - state["start_ts"] + offset) * 1000)

        idx = _find_lyric_index(lines, pos_ms)

        def _at(i):
            if 0 <= i < len(lines):
                return lines[i]["text"] or "♪"
            return EMPTY

        if idx < 0:
            ui["lyric_prev2"].content = EMPTY
            ui["lyric_prev"].content = EMPTY
            ui["lyric_current"].content = "♪"
            ui["lyric_next"].content = _at(0)
            ui["lyric_next2"].content = _at(1)
        else:
            ui["lyric_prev2"].content = _at(idx - 2)
            ui["lyric_prev"].content = _at(idx - 1)
            ui["lyric_current"].content = _at(idx) or "♪"
            ui["lyric_next"].content = _at(idx + 1)
            ui["lyric_next2"].content = _at(idx + 2)

    async def lyrics_ticker():
        try:
            while getConfigData().get("lastfm_enabled"):
                try:
                    _render_lyrics()
                except Exception as e:
                    log(f"Lyrics ticker error: {e}", "ERROR")
                await asyncio.sleep(0.25)
        except asyncio.CancelledError:
            pass

    async def apply_presence(track, start_ts=0, duration_ms=0, large_image_key=None):
        try:
            if track is None:
                await bot.change_presence(activity=None)
                return

            kwargs = {
                "name": track["name"],
                "type": discord.ActivityType.listening,
                "details": track["name"],
            }
            if track["artist"]:
                kwargs["state"] = f"by {track['artist']}"

            assets = {}
            if large_image_key:
                assets["large_image"] = large_image_key
                assets["large_text"] = track["album"] or "Last.fm"
            elif track["image"]:
                assets["large_image"] = track["image"]
                assets["large_text"] = track["album"] or "Last.fm"
            if assets:
                kwargs["assets"] = assets

            if start_ts:
                timestamps = {"start": int(start_ts * 1000)}
                if duration_ms and duration_ms > 0:
                    timestamps["end"] = int(start_ts * 1000) + int(duration_ms)
                kwargs["timestamps"] = timestamps

            app_id = (getConfigData().get("lastfm_application_id") or "").strip()
            if app_id and app_id.isdigit():
                kwargs["application_id"] = int(app_id)

            if track["url"]:
                kwargs["url"] = track["url"]

            activity = discord.Activity(**kwargs)
            await bot.change_presence(activity=activity)
        except Exception as e:
            log(f"Error setting presence: {e}", "ERROR")

    def _sync_ui(track):
        now_text = state["ui"].get("now_text")
        status_text = state["ui"].get("status_text")
        if now_text is not None:
            if track:
                album = f" · {track['album']}" if track["album"] else ""
                now_text.content = f"Now playing: {track['name']} — {track['artist']}{album}"
            else:
                now_text.content = "Now playing: — (nothing)"
        if status_text is not None:
            enabled = getConfigData().get("lastfm_enabled")
            running = bool(state["task"] and not state["task"].done())
            status_text.content = (
                "Status: running" if (enabled and running) else "Status: stopped"
            )

    async def presence_loop():
        log("Presence loop started.", "SUCCESS")
        try:
            while getConfigData().get("lastfm_enabled"):
                try:
                    track = await fetch_now_playing()
                    key = f"{track['name']}|{track['artist']}" if track else None
                    if key != state["last_key"]:
                        if track:
                            try:
                                poll_iv = max(
                                    MIN_INTERVAL,
                                    int(getConfigData().get("lastfm_update_interval", 3)),
                                )
                            except (TypeError, ValueError):
                                poll_iv = 3
                            # Compensate for scrobble delay (~1.5s) + avg poll lag
                            estimated_lag = (poll_iv / 2.0) + 1.5
                            state["start_ts"] = time.time() - estimated_lag
                            state["duration_ms"] = await fetch_track_duration(track)
                            proxied = await proxy_external_image(track["image"])
                            await apply_presence(
                                track,
                                start_ts=state["start_ts"],
                                duration_ms=state["duration_ms"],
                                large_image_key=proxied,
                            )
                            state["lyrics"] = []
                            state["lyrics_key"] = None
                            asyncio.create_task(
                                refresh_lyrics_for(track, state["duration_ms"])
                            )
                            dur_str = (
                                f" ({state['duration_ms'] // 1000}s)"
                                if state["duration_ms"] else ""
                            )
                            log(
                                f"Now playing: {track['name']} - {track['artist']}{dur_str}",
                                "INFO",
                            )
                        else:
                            state["start_ts"] = 0
                            state["duration_ms"] = 0
                            state["lyrics"] = []
                            state["lyrics_key"] = None
                            await apply_presence(None)
                            _set_lyrics_placeholder("—")
                            log("Nothing playing; presence cleared.", "INFO")
                        state["last_key"] = key
                    _sync_ui(track)
                except Exception as e:
                    log(f"Loop iteration error: {e}", "ERROR")

                try:
                    interval = max(
                        MIN_INTERVAL,
                        int(getConfigData().get("lastfm_update_interval", 3)),
                    )
                except (TypeError, ValueError):
                    interval = 3
                await asyncio.sleep(interval)
        except asyncio.CancelledError:
            pass
        finally:
            try:
                await bot.change_presence(activity=None)
            except Exception:
                pass
            state["last_key"] = None
            state["start_ts"] = 0
            state["duration_ms"] = 0
            log("Presence loop stopped.", "INFO")

    def start_loop():
        if state["task"] and not state["task"].done():
            return False
        updateConfigData("lastfm_enabled", True)
        state["task"] = asyncio.create_task(presence_loop())
        if not (state["lyrics_task"] and not state["lyrics_task"].done()):
            state["lyrics_task"] = asyncio.create_task(lyrics_ticker())
        return True

    def stop_loop():
        updateConfigData("lastfm_enabled", False)
        task = state["task"]
        if task and not task.done():
            task.cancel()
        state["task"] = None
        ltask = state["lyrics_task"]
        if ltask and not ltask.done():
            ltask.cancel()
        state["lyrics_task"] = None
        state["lyrics"] = []
        state["lyrics_key"] = None
        _set_lyrics_placeholder("—")

    @bot.command(
        name="lastfm",
        aliases=["lfm"],
        usage="<subcommand> [args]",
        description="Last.fm to Discord Rich Presence controls."
    )
    async def lastfm_cmd(ctx, *, args: str = ""):
        try:
            await ctx.message.delete()
        except Exception:
            pass

        parts = args.strip().split(maxsplit=1)
        sub = parts[0].lower() if parts else ""
        rest = parts[1].strip() if len(parts) > 1 else ""
        prefix = getConfigData().get("prefix", "<p>")

        if sub in ("", "help", "?"):
            help_text = (
                f"**Last.fm Rich Presence**\n"
                f"`{prefix}lastfm start` — start the presence loop\n"
                f"`{prefix}lastfm stop` — stop and clear presence\n"
                f"`{prefix}lastfm status` — show current state\n"
                f"`{prefix}lastfm now` — show what Last.fm reports now\n"
                f"`{prefix}lastfm setuser <username>` — set Last.fm username\n"
                f"`{prefix}lastfm setkey <api_key>` — set Last.fm API key\n"
                f"`{prefix}lastfm setappid <id>` — Discord application id (for album art)\n"
                f"`{prefix}lastfm setinterval <seconds>` — poll interval (min {MIN_INTERVAL}, default 3)\n"
            )
            await ctx.send(help_text, silent=True)
            return

        if sub == "start":
            if not getConfigData().get("lastfm_username") or not getConfigData().get("lastfm_api_key"):
                await ctx.send("Set your Last.fm username and API key first.", silent=True)
                return
            started = start_loop()
            await ctx.send("Started." if started else "Already running.", silent=True)

        elif sub == "stop":
            stop_loop()
            await ctx.send("Stopped.", silent=True)

        elif sub == "status":
            enabled = getConfigData().get("lastfm_enabled")
            running = bool(state["task"] and not state["task"].done())
            user = getConfigData().get("lastfm_username") or "<not set>"
            has_key = "yes" if getConfigData().get("lastfm_api_key") else "no"
            app_id = getConfigData().get("lastfm_application_id") or "<not set>"
            interval = getConfigData().get("lastfm_update_interval", 15)
            await ctx.send(
                f"**Last.fm RPC status**\n"
                f"Enabled: `{enabled}` | Running: `{running}`\n"
                f"User: `{user}` | API key set: `{has_key}` | App id: `{app_id}` | Interval: `{interval}s`",
                silent=True,
            )

        elif sub == "now":
            track = await fetch_now_playing()
            if not track:
                await ctx.send("Nothing playing right now.", silent=True)
            else:
                album_part = f" from *{track['album']}*" if track["album"] else ""
                await ctx.send(
                    f"Now playing: **{track['name']}** by *{track['artist']}*{album_part}",
                    silent=True,
                )

        elif sub == "setuser":
            if not rest:
                await ctx.send(f"Usage: `{prefix}lastfm setuser <username>`", silent=True)
                return
            updateConfigData("lastfm_username", rest)
            await ctx.send(f"Username set to `{rest}`.", silent=True)

        elif sub == "setkey":
            if not rest:
                await ctx.send(f"Usage: `{prefix}lastfm setkey <api_key>`", silent=True)
                return
            updateConfigData("lastfm_api_key", rest)
            state["duration_cache"].clear()
            await ctx.send("API key saved.", silent=True)

        elif sub == "setappid":
            cleaned = rest.strip()
            if cleaned and not cleaned.isdigit():
                await ctx.send("Invalid application id (must be digits only).", silent=True)
                return
            updateConfigData("lastfm_application_id", cleaned)
            state["asset_cache"].clear()
            await ctx.send(
                f"Application id {'cleared' if not cleaned else f'set to `{cleaned}`'}.",
                silent=True,
            )

        elif sub == "setinterval":
            try:
                value = max(MIN_INTERVAL, int(rest))
            except (TypeError, ValueError):
                await ctx.send(
                    f"Invalid number. Give seconds as an integer (min {MIN_INTERVAL}).",
                    silent=True,
                )
                return
            updateConfigData("lastfm_update_interval", value)
            await ctx.send(f"Interval set to {value}s.", silent=True)

        else:
            await ctx.send(f"Unknown subcommand `{sub}`. Try `{prefix}lastfm help`.", silent=True)

    try:
        tab = Tab(name="Last.fm RPC", icon="music", title="Last.fm Rich Presence")
        container = tab.create_container(type="rows", gap=6)

        cfg_card = container.create_card(gap=4)
        cfg_card.create_ui_element(
            UI.Text, content="Configuration", size="xl", weight="bold"
        )
        cfg_card.create_ui_element(
            UI.Text,
            content="Get an API key at https://www.last.fm/api/account/create — only the key is needed.\nLyrics are so bad rn since it's impossible to sync",
            size="sm",
        )

        user_input = cfg_card.create_ui_element(
            UI.Input,
            label="Last.fm Username",
            placeholder="your last.fm username",
            value=getConfigData().get("lastfm_username", ""),
            full_width=True,
        )
        def _on_user(v):
            updateConfigData("lastfm_username", (v or "").strip())
        user_input.onInput = _on_user

        key_input = cfg_card.create_ui_element(
            UI.Input,
            label="Last.fm API Key",
            placeholder="32-char api key",
            value=getConfigData().get("lastfm_api_key", ""),
            full_width=True,
        )
        def _on_key(v):
            updateConfigData("lastfm_api_key", (v or "").strip())
            state["duration_cache"].clear()
        key_input.onInput = _on_key

        appid_input = cfg_card.create_ui_element(
            UI.Input,
            label="Discord Application ID (enables album art)",
            placeholder="create one at discord.com/developers/applications",
            value=getConfigData().get("lastfm_application_id", ""),
            description="Required to render external album art via Discord's proxy.",
            full_width=True,
        )
        def _on_appid(v):
            cleaned = (v or "").strip()
            if cleaned and not cleaned.isdigit():
                return
            updateConfigData("lastfm_application_id", cleaned)
            state["asset_cache"].clear()
        appid_input.onInput = _on_appid

        interval_input = cfg_card.create_ui_element(
            UI.Input,
            label=f"Poll interval (seconds, min {MIN_INTERVAL})",
            placeholder="3",
            value=str(getConfigData().get("lastfm_update_interval", 3)),
            description="Lower = closer to instant, but more API calls.",
            full_width=True,
        )
        def _on_interval(v):
            try:
                updateConfigData("lastfm_update_interval", max(MIN_INTERVAL, int(v)))
            except (TypeError, ValueError):
                pass
        interval_input.onInput = _on_interval

        offset_input = cfg_card.create_ui_element(
            UI.Input,
            label="Lyrics offset (seconds, can be negative)",
            placeholder="0",
            value=str(getConfigData().get("lastfm_lyrics_offset", 0)),
            description="Positive = push lyrics forward (fix lag). Negative = hold back.",
            full_width=True,
        )
        def _on_offset(v):
            try:
                updateConfigData("lastfm_lyrics_offset", float(v))
            except (TypeError, ValueError):
                pass
        offset_input.onInput = _on_offset

        nudge_group = cfg_card.create_group(type="columns", gap=2)
        minus_btn = nudge_group.create_ui_element(
            UI.Button, label="-0.5s", variant="bordered", size="sm"
        )
        minus2_btn = nudge_group.create_ui_element(
            UI.Button, label="-2s", variant="bordered", size="sm"
        )
        reset_btn = nudge_group.create_ui_element(
            UI.Button, label="Reset", variant="flat", size="sm"
        )
        plus2_btn = nudge_group.create_ui_element(
            UI.Button, label="+2s", variant="bordered", size="sm"
        )
        plus_btn = nudge_group.create_ui_element(
            UI.Button, label="+0.5s", variant="bordered", size="sm"
        )

        def _nudge(delta):
            try:
                cur = float(getConfigData().get("lastfm_lyrics_offset", 0) or 0)
            except (TypeError, ValueError):
                cur = 0.0
            new_val = round(cur + delta, 2)
            updateConfigData("lastfm_lyrics_offset", new_val)
            offset_input.value = str(new_val)

        minus_btn.onClick = lambda: _nudge(-0.5)
        minus2_btn.onClick = lambda: _nudge(-2.0)
        plus_btn.onClick = lambda: _nudge(0.5)
        plus2_btn.onClick = lambda: _nudge(2.0)
        def _reset_offset():
            updateConfigData("lastfm_lyrics_offset", 0.0)
            offset_input.value = "0.0"
        reset_btn.onClick = _reset_offset

        ctrl_card = container.create_card(gap=4)
        ctrl_card.create_ui_element(UI.Text, content="Controls", size="lg", weight="bold")
        status_text = ctrl_card.create_ui_element(
            UI.Text, content="Status: stopped", size="base"
        )
        now_text = ctrl_card.create_ui_element(
            UI.Text, content="Now playing: —", size="sm"
        )

        state["ui"]["tab"] = tab
        state["ui"]["status_text"] = status_text
        state["ui"]["now_text"] = now_text

        btn_group = ctrl_card.create_group(type="columns", gap=3)
        start_btn = btn_group.create_ui_element(UI.Button, label="Start", variant="cta")
        stop_btn = btn_group.create_ui_element(
            UI.Button, label="Stop", variant="bordered", color="danger"
        )

        async def _on_start():
            start_btn.loading = True
            try:
                if not getConfigData().get("lastfm_username") or not getConfigData().get("lastfm_api_key"):
                    tab.toast(
                        title="Missing setup",
                        description="Set username and API key first.",
                        type="ERROR",
                    )
                    return
                start_loop()
                _sync_ui(None)
                tab.toast(title="Last.fm RPC", description="Started.", type="SUCCESS")
            finally:
                start_btn.loading = False
        start_btn.onClick = _on_start

        async def _on_stop():
            stop_btn.loading = True
            try:
                stop_loop()
                now_text.content = "Now playing: —"
                _sync_ui(None)
                tab.toast(title="Last.fm RPC", description="Stopped.", type="INFO")
            finally:
                stop_btn.loading = False
        stop_btn.onClick = _on_stop

        lyrics_card = container.create_card(
            gap=3,
            vertical_align="center",
            horizontal_align="center",
        )
        lyrics_card.create_ui_element(
            UI.Text,
            content="Lyrics",
            size="lg",
            weight="bold",
            align="center",
            color="#888888",
        )
        lyric_prev2 = lyrics_card.create_ui_element(
            UI.Text, content=EMPTY, size="sm", color="#444444", align="center"
        )
        lyric_prev = lyrics_card.create_ui_element(
            UI.Text, content=EMPTY, size="base", color="#6b6b6b", align="center"
        )
        lyric_current = lyrics_card.create_ui_element(
            UI.Text,
            content="—",
            size="2xl",
            weight="bold",
            color="#FFFFFF",
            align="center",
        )
        lyric_next = lyrics_card.create_ui_element(
            UI.Text, content=EMPTY, size="base", color="#6b6b6b", align="center"
        )
        lyric_next2 = lyrics_card.create_ui_element(
            UI.Text, content=EMPTY, size="sm", color="#444444", align="center"
        )

        state["ui"]["lyric_prev2"] = lyric_prev2
        state["ui"]["lyric_prev"] = lyric_prev
        state["ui"]["lyric_current"] = lyric_current
        state["ui"]["lyric_next"] = lyric_next
        state["ui"]["lyric_next2"] = lyric_next2

        _sync_ui(None)
        _set_lyrics_placeholder("—")
        tab.render()
    except Exception as e:
        log(f"Failed to build UI tab: {e}", "ERROR")

    if getConfigData().get("lastfm_enabled"):
        try:
            start_loop()
            log("Auto-resumed previous session.", "INFO")
        except Exception as e:
            log(f"Auto-start failed: {e}", "ERROR")


lastfm_rpc_script()
