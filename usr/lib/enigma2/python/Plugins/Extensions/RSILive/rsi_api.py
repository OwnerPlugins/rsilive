#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
RSI programme lists and stream resolver (SRG SSR Integration Layer).

Only unprotected videos are offered: DRM protected and blocked
(e.g. geoblocked) items are skipped.
"""

import json
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen

"""
#############################################################
#  RSILive - RSI Play TV for Enigma2                        #
#  Created by: Lululla (https://github.com/OwnerPlugins)    #
#  Version: 1.0                                             #
#  License: GPLv3                                           #
#  Last Modified: 2026-06-26                                #
#############################################################

HELPERS MODULE - RSILive plugin

MAIN FEATURES:
• Screen resolution detection (HD/FHD/UHD)
• Dynamic skin loading based on resolution
• Executable path finder (yt-dlp, etc.)
• Cache directory management
• Plugin path constants
• File and directory utilities

FUNCTIONS:
• get_screen_resolution() - Returns (width, height) of Enigma2 desktop
• get_resolution_type() - Returns 'hd', 'fhd', or 'uhd' based on screen width
• load_skin(screen_name) - Loads skin XML for current resolution (fallback to HD)
• find_executable(name) - Searches PATH for executable
• get_cache_path(filename) - Returns path for cache files in /tmp
• ensure_dir(path) - Creates directory if it doesn't exist

USAGE:
    from .helpers import PLUGIN_PATH, load_skin, find_executable

    skin = load_skin("main")
    ytdlp = find_executable("yt-dlp")
    cache = get_cache_path("videos.json")

VERSION HISTORY:
v1.0 - Initial release with resolution detection and skin loading
#############################################################
"""


IL_URL = "https://il.srgssr.ch/integrationlayer/2.0/"
TOKEN_URL = "https://tp.srgssr.ch/akahd/token?acl=/{}/{}/*"
TIMEOUT = 10
PAGE_SIZE = 40
CHECK_WORKERS = 5


class RSIUnavailable(Exception):
    """The video exists but cannot be played (blocked, DRM, no stream)"""


def _get_json(url):
    request = Request(url, headers={"Accept": "application/json"})
    with urlopen(request, timeout=TIMEOUT) as response:
        return json.loads(response.read().decode("utf-8"))


def _set_query(url, params, remove=()):
    """Return url with params added and the names in remove dropped"""
    parts = urlsplit(url)
    query = [q for q in parse_qsl(parts.query) if q[0] not in remove]
    query.extend(params)
    return urlunsplit(parts._replace(query=urlencode(query)))


class RSIApi:
    def __init__(self):
        print("[RSILive DEBUG] RSIApi __init__")

    def get_live_channels(self):
        """Return the RSI live TV channel names.

        No stream URL is provided: RSI live TV is DRM protected and only
        available in Switzerland, so it cannot be played by this plugin.
        """
        return ["RSI La 1", "RSI La 2"]

    def _find_stream(self, urn):
        """Return the clear HLS resource and its URL, or raise RSIUnavailable"""
        data = _get_json(IL_URL + "mediaComposition/byUrn/" + urn)
        chapters = data.get("chapterList") or []
        main_urn = data.get("chapterUrn") or urn
        chapter = next(
            (c for c in chapters if c.get("urn") == main_urn), None)
        if chapter is None:
            raise RSIUnavailable("Video not available")

        # When the item is an extract, play only that part of the video
        segment = next(
            (s for s in chapter.get("segmentList") or []
             if s.get("urn") == urn), None)

        reason = chapter.get("blockReason")
        if segment and not reason:
            reason = segment.get("blockReason")
        if reason == "GEOBLOCK":
            raise RSIUnavailable("This video is only available in Switzerland")
        if reason:
            raise RSIUnavailable(
                "This video is not available ({})".format(reason))

        resources = chapter.get("resourceList") or []
        clear = [
            r for r in resources
            if r.get("protocol") == "HLS" and r.get("url")
            and not r.get("drmList")
        ]
        if not clear:
            if any(r.get("drmList") for r in resources):
                raise RSIUnavailable("This video is DRM protected")
            raise RSIUnavailable("No playable stream found")

        resource = next(
            (r for r in clear if r.get("quality") == "HD"),
            clear[0])
        url = resource["url"]
        if segment and segment.get("markOut"):
            url = _set_query(url, [
                ("start", int(segment.get("markIn") or 0) // 1000),
                ("end", int(segment["markOut"]) // 1000),
            ], remove=("start", "end"))
        return resource, url

    def resolve(self, urn):
        """Return a playable URL for urn (call it right before playback)"""
        resource, url = self._find_stream(urn)
        if resource.get("tokenType") == "NONE":
            return url
        path = urlsplit(url).path.split("/")
        if len(path) < 3:
            return url
        try:
            token = _get_json(TOKEN_URL.format(path[1], path[2]))
            auth = (token.get("token") or {}).get("authparams")
        except Exception as e:
            print("[RSILive] Token request failed: {}".format(e))
            auth = None
        if auth:
            url += ("&" if "?" in url else "?") + auth
        return url

    def _is_playable(self, urn):
        try:
            self._find_stream(urn)
            return True
        except RSIUnavailable:
            return False
        except Exception as e:
            print("[RSILive] Check failed for {}: {}".format(urn, e))
            return False

    def get_programmes(self, kind, cancelled=lambda: False):
        """Return the playable videos of a list.

        kind: "trending", "latestEpisodes" or "mostClicked"
        cancelled: called before each check, True stops further requests
        """
        data = _get_json(
            "{}rsi/mediaList/video/{}?pageSize={}".format(
                IL_URL, kind, PAGE_SIZE))
        media = {}
        for item in data.get("mediaList") or []:
            urn = item.get("urn")
            if urn and not item.get("blockReason"):
                media.setdefault(urn, item)

        with ThreadPoolExecutor(max_workers=CHECK_WORKERS) as pool:
            playable = list(pool.map(
                lambda urn: not cancelled() and self._is_playable(urn), media))

        videos = []
        for (urn, item), ok in zip(media.items(), playable):
            if not ok:
                continue
            name = item.get("title") or urn
            date = (item.get("date") or "")[:10].split("-")
            if len(date) == 3:
                name = "{}.{} {}".format(date[2], date[1], name)
            videos.append({
                "name": name,
                "urn": urn,
                "country": "Switzerland",
                "language": "Italian"
            })
        return videos
