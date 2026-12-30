#!/usr/bin/python
# -*- coding: utf-8 -*-

from __future__ import division

# Standard library imports
import base64
import codecs
import json
import os
import re
import tempfile
import time
from datetime import datetime, timedelta
from itertools import cycle, islice

try:
    from http.client import HTTPConnection
    HTTPConnection.debuglevel = 0
except ImportError:
    from httplib import HTTPConnection
    HTTPConnection.debuglevel = 0

try:
    from urllib.parse import urlparse
except:
    from urlparse import urlparse

try:
    from xml.dom import minidom
except ImportError:
    pass

# Third-party imports
import requests
from PIL import Image
from requests.adapters import HTTPAdapter, Retry
from twisted.web.client import downloadPage

# Enigma2 components
from Components.ActionMap import ActionMap
from Components.Pixmap import Pixmap
from Components.ProgressBar import ProgressBar
from Components.Sources.List import List
from Components.config import ConfigClock, ConfigText, NoSave
from RecordTimer import RecordTimerEntry
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen
from Screens.VirtualKeyBoard import VirtualKeyBoard
from ServiceReference import ServiceReference
from Tools.LoadPixmap import LoadPixmap
from enigma import eEPGCache, eServiceReference, eTimer

# Local application/library-specific imports
from . import _
from . import xstreamity_globals as glob
from .plugin import cfg, common_path, dir_tmp, pythonVer, screenwidth, skin_directory, hasConcurrent, hasMultiprocessing, debugs, isDreambox
from .utils import build_playing_service_ref
from .xStaticText import StaticText

# HTTPS twisted client hack (shared SNI helper)
from .sslfactory import SNIFactory, sslverify

epgimporter = os.path.isdir("/usr/lib/enigma2/python/Plugins/Extensions/EPGImport")

hdr = {
    'User-Agent': str(cfg.useragent.value)
}


def normalize_custom_sid(custom_sid):
    """Return a valid seven-field DVB service reference or an empty string."""
    try:
        string_types = (basestring,)
    except NameError:
        string_types = (str,)

    if not isinstance(custom_sid, string_types):
        return ""

    custom_sid = custom_sid.strip()
    if not custom_sid or custom_sid.lower() in {"0", "none", "null"}:
        return ""

    if custom_sid.startswith(":0"):
        custom_sid = "1" + custom_sid
    elif custom_sid[0].isdigit():
        custom_sid = "1" + custom_sid[1:]

    parts = custom_sid.split(":")[:7]
    if len(parts) != 7 or any(not part for part in parts):
        return ""

    try:
        for part in parts:
            int(part, 16)
    except ValueError:
        return ""

    return ":".join(parts)

if pythonVer == 3:
    superscript_to_normal = str.maketrans(
        '⁰¹²³⁴⁵⁶⁷⁸⁹ᵃᵇᶜᵈᵉᶠᵍʰⁱʲᵏˡᵐⁿᵒᵖʳˢᵗᵘᵛʷˣʸᶻ'
        'ᴬᴮᴰᴱᴳᴴᴵᴶᴷᴸᴹᴺᴼᴾᴿᵀᵁⱽᵂ⁺⁻⁼⁽⁾',
        '0123456789abcdefghijklmnoprstuvwxyz'
        'ABDEGHIJKLMNOPRTUVW+-=()'
    )


def normalize_superscripts(text):
    return text.translate(superscript_to_normal)


def clean_names(streams):
    for item in streams:
        for field in ("name", "category_name"):
            if field in item and isinstance(item[field], str):
                item[field] = normalize_superscripts(item[field])
    return streams


class XStreamity_Live_Categories(Screen):
    ALLOW_SUSPEND = True

    def __init__(self, session):
        if debugs:
            print("*** __init__ ***")
        Screen.__init__(self, session)
        self.session = session
        glob.categoryname = "live"

        if cfg.interface.value == "xstreamity":
            skin_path = os.path.join(skin_directory, cfg.interface.value, cfg.xstreamity_skin.value)

        if cfg.interface.value == "xklass":
            skin_path = os.path.join(skin_directory, cfg.interface.value, cfg.xklass_skin.value)

        skin = os.path.join(skin_path, "live_categories.xml")
        if isDreambox:
            skin = os.path.join(skin_path, "DreamOS/live_categories.xml")

        with codecs.open(skin, "r", encoding="utf-8") as f:
            self.skin = f.read()

        self.playlists_json = cfg.playlists_json.value
        self.setup_title = _("Live Categories")
        self.main_title = _("Live TV")
        self.group_title = ""

        self["main_title"] = StaticText(self.main_title)

        self.main_list = []
        self["main_list"] = List(self.main_list, enableWrapAround=True)

        self["x_title"] = StaticText()
        self["x_description"] = StaticText()

        self["picon"] = Pixmap()
        self["picon"].hide()

        self["progress"] = ProgressBar()
        self["progress"].hide()

        # skin epg variables
        self["epg_bg"] = Pixmap()
        self["epg_bg"].hide()

        self.epglist = []
        self["epg_list"] = List(self.epglist, enableWrapAround=True)

        # skin short epg variables
        self.epgshortlist = []
        self["epg_short_list"] = List(self.epgshortlist, enableWrapAround=True)
        self["epg_short_list"].onSelectionChanged.append(self.displayShortEPG)

        # xmltv variables
        self.xmltvdownloaded = False
        self.xmltv_channel_list = []

        # pagination variables
        self["page"] = StaticText("")
        self["listposition"] = StaticText("")
        self.itemsperpage = 10

        self.searchString = ""
        self.filterresult = ""

        self.showingshortEPG = False

        self.chosen_category = ""

        self.pin = False

        self.sortindex = 0
        self.sortText = _("Sort: A-Z")

        self.epgtimeshift = 0
        self.level = 1
        glob.current_level = 1

        self.selectedlist = self["main_list"]

        self._picon_req_id = 0

        self.host = glob.active_playlist["playlist_info"]["host"]
        self.username = glob.active_playlist["playlist_info"]["username"]
        self.password = glob.active_playlist["playlist_info"]["password"]
        self.output = glob.active_playlist["playlist_info"]["output"]
        self.name = glob.active_playlist["playlist_info"]["name"]

        self.player_api = glob.active_playlist["playlist_info"]["player_api"]

        next_url = str(self.player_api) + "&action=get_live_categories"

        full_url = glob.active_playlist["playlist_info"]["full_url"]

        self.unique_ref = 0

        for j in str(full_url):
            value = ord(j)
            self.unique_ref += value

        epglocation = os.path.join(str(cfg.epglocation.value).rstrip("/"), "iptv-epg")
        self.epgfolder = os.path.join(epglocation, str(self.name))
        self.epgjsonfile = os.path.join(self.epgfolder, "epg.json")
        self._epg_json_cache = None
        self._epg_json_cache_mtime = 0

        self.original_active_playlist = glob.active_playlist
        self.firstrun = True

        self._px_play = LoadPixmap(os.path.join(common_path, "play.png"))
        self._px_fav = LoadPixmap(os.path.join(common_path, "favourite.png"))
        self._px_watching = LoadPixmap(os.path.join(common_path, "watching.png"))
        self._px_more = LoadPixmap(os.path.join(common_path, "more.png"))

        self._re_bouquet_marker = re.compile(r"[^\w\s()\[\]]", re.U)

        if screenwidth.width() == 2560:
            self.picon_size = (294, 176)
        elif screenwidth.width() > 1280:
            self.picon_size = (220, 130)
        else:
            self.picon_size = (147, 88)

        self.adult_keywords = set([
            "adult", "+18", "18+", "18 rated", "xxx", "sex", "porn",
            "voksen", "volwassen", "aikuinen", "Erwachsene", "dorosly",
            "взрослый", "vuxen", "£дорослий"
        ])

        # buttons / keys
        self["key_red"] = StaticText(_("Back"))
        self["key_green"] = StaticText(_("OK"))
        self["key_yellow"] = StaticText(self.sortText)
        self["key_blue"] = StaticText(_("Search"))
        self["key_epg"] = StaticText("")
        self["key_menu"] = StaticText("")

        menu_handler = self.showHiddenList

        if cfg.interface.value == "xklass":
            menu_handler = self.showPopupMenu

        self["category_actions"] = ActionMap(["XStreamityActions"], {
            "cancel": self.back,
            "red": self.back,
            "ok": self.parentalCheck,
            "green": self.parentalCheck,
            "yellow": self.sort,
            "blue": self.search,
            "left": self.pageUp,
            "right": self.pageDown,
            "up": self.goUp,
            "down": self.goDown,
            "channelUp": self.pageUp,
            "channelDown": self.pageDown,
            "0": self.reset,
            "menu": menu_handler,
        }, -2)

        self["channel_actions"] = ActionMap(["XStreamityActions"], {
            "cancel": self.back,
            "red": self.back,
            "ok": self.parentalCheck,
            "green": self.parentalCheck,
            "yellow": self.sort,
            "blue": self.search,
            "epg": self.nownext,
            "info": self.nownext,
            "text": self.nownext,
            "epg_long": self.shortEPG,
            "info_long": self.shortEPG,
            "text_long": self.shortEPG,
            "left": self.pageUp,
            "right": self.pageDown,
            "up": self.goUp,
            "down": self.goDown,
            "channelUp": self.pageUp,
            "channelDown": self.pageDown,
            "rec": self.downloadStream,
            "5": self.downloadStream,
            "tv": self.favourite,
            "stop": self.favourite,
            "0": self.reset,
            "menu": menu_handler,
            "7": self.epgminus,
            "8": self.epgreset,
            "9": self.epgplus,
        }, -2)

        self['menu_actions'] = ActionMap(["XStreamityActions"], {
            "cancel": self.closeChoiceBoxDialog,
            "red": self.closeChoiceBoxDialog,
            "menu": self.closeChoiceBoxDialog,
        }, -2)

        self["menu_actions"].setEnabled(False)
        self["channel_actions"].setEnabled(False)

        glob.nextlist = []
        glob.nextlist.append({"next_url": next_url, "index": 0, "level": self.level, "sort": self.sortText, "filter": ""})

        self.timer = eTimer()

        self.timerImage = eTimer()
        try:
            self.timerImage.callback.append(self.downloadImage)
        except:
            self.timerImage_conn = self.timerImage.timeout.connect(self.downloadImage)

        self.onFirstExecBegin.append(self.start)

        if cfg.interface.value == "xklass":
            try:
                self.closeChoiceBoxDialog()
            except Exception as e:
                print(e)

        self.onLayoutFinish.append(self.__layoutFinished)

    def start(self):
        if debugs:
            print("*** start ***")
        if cfg.interface.value == "xklass":
            self.initGlobals()
            self.onShow.append(self.refresh)
            self.onHide.append(self.__onHide)

        else:
            self.createSetup()

    def __onHide(self):
        glob.current_level = self.level

    def __layoutFinished(self):
        self.setTitle(self.setup_title)

    def _get_epg_json(self):
        if debugs:
            print("*** _get_epg_json***")

        try:
            mtime = os.path.getmtime(self.epgjsonfile)
        except Exception:
            self._epg_json_cache = None
            self._epg_json_cache_mtime = 0
            return None

        if self._epg_json_cache is not None and self._epg_json_cache_mtime == mtime:
            return self._epg_json_cache

        try:
            with open(self.epgjsonfile, "rb") as f:
                self._epg_json_cache = json.load(f)
                self._epg_json_cache_mtime = mtime
                return self._epg_json_cache
        except Exception:
            self._epg_json_cache = None
            self._epg_json_cache_mtime = 0
            return None

    def _stopTimerImage(self):
        if debugs:
            print("*** _stopTimerImage ***")
        # Stop any scheduled timer fire
        try:
            if self.timerImage:
                self.timerImage.stop()
        except:
            pass

        # Invalidate any in-flight downloadPage callbacks (zap protection)
        try:
            self._picon_req_id += 1
        except:
            self._picon_req_id = 1

    def initGlobals(self):
        if debugs:
            print("*** initGlobals ***")

        self.host = glob.active_playlist["playlist_info"]["host"]
        self.username = glob.active_playlist["playlist_info"]["username"]
        self.password = glob.active_playlist["playlist_info"]["password"]
        self.output = glob.active_playlist["playlist_info"]["output"]
        self.name = glob.active_playlist["playlist_info"]["name"]

        self.player_api = glob.active_playlist["playlist_info"]["player_api"]

        full_url = glob.active_playlist["playlist_info"]["full_url"]

        self.p_live_categories_url = str(self.player_api) + "&action=get_live_categories"
        self.p_vod_categories_url = str(self.player_api) + "&action=get_vod_categories"
        self.p_series_categories_url = str(self.player_api) + "&action=get_series_categories"
        self.p_live_streams_url = str(self.player_api) + "&action=get_live_streams"

        epglocation = os.path.join(str(cfg.epglocation.value).rstrip("/"), "iptv-epg")
        self.epgfolder = os.path.join(epglocation, str(self.name))
        self.epgjsonfile = os.path.join(self.epgfolder, "epg.json")
        self._epg_json_cache = None
        self._epg_json_cache_mtime = 0

        self.unique_ref = 0

        for j in str(full_url):
            value = ord(j)
            self.unique_ref += value

        if self.level == 1:
            next_url = str(self.player_api) + "&action=get_live_categories"
            glob.nextlist = []
            glob.nextlist.append({"next_url": next_url, "index": 0, "level": self.level, "sort": self.sortText, "filter": ""})

    def refresh(self):
        if debugs:
            print("*** refresh ***")

        self.level = glob.current_level
        self.xmltvdownloaded = False

        if not glob.ChoiceBoxDialog:
            if self.level == 1:
                self["category_actions"].setEnabled(True)
                self["channel_actions"].setEnabled(False)
                self["menu_actions"].setEnabled(False)
            elif self.level == 2:
                self["category_actions"].setEnabled(False)
                self["channel_actions"].setEnabled(True)
                self["menu_actions"].setEnabled(False)

        sameplaylist = True

        if self.original_active_playlist["playlist_info"]["full_url"] != glob.active_playlist["playlist_info"]["full_url"]:
            if self.level == 1:
                self.reset()
            elif self.level == 2:
                self.back()
                self.reset()
            glob.active_playlist["data"]["live_streams"] = []
            sameplaylist = False
            self.initGlobals()

            if not glob.active_playlist["player_info"]["showlive"]:
                self.original_active_playlist = glob.active_playlist
                self.close()
            else:
                self.original_active_playlist = glob.active_playlist
                self.makeUrlList()

        if self.firstrun or not sameplaylist:
            self.firstrun = False
            self.resetButtons()
            self.createSetup()

        if sameplaylist:
            if self["main_list"].getCurrent():
                self["main_list"].setIndex(glob.nextlist[-1]["index"])
            self.selectionChanged()

    def makeUrlList(self):
        if debugs:
            print("*** makeUrlList ***")

        self.url_list = []

        player_api = str(glob.active_playlist["playlist_info"].get("player_api", ""))
        full_url = str(glob.active_playlist["playlist_info"].get("full_url", ""))
        domain = str(glob.active_playlist["playlist_info"].get("domain", ""))
        username = str(glob.active_playlist["playlist_info"].get("username", ""))
        password = str(glob.active_playlist["playlist_info"].get("password", ""))
        if "get.php" in full_url and domain and username and password:
            self.url_list.append([player_api, 0])
            self.url_list.append([self.p_live_categories_url, 1])
            self.url_list.append([self.p_vod_categories_url, 2])
            self.url_list.append([self.p_series_categories_url, 3])
            self.url_list.append([self.p_live_streams_url, 4])

        self.process_downloads()

    def download_url(self, url):
        if debugs:
            print("*** download_url ***")

        index = url[1]
        response = None

        retries = Retry(total=1, backoff_factor=1)
        adapter = HTTPAdapter(max_retries=retries)

        with requests.Session() as http:
            http.mount("http://", adapter)
            http.mount("https://", adapter)

            try:
                r = http.get(url[0], headers=hdr, timeout=(10, 20), verify=False)
                r.raise_for_status()

                # Get Content-Type from headers
                content_type = r.headers.get('Content-Type', '')

                # Handle JSON content directly
                if 'application/json' in content_type:
                    try:
                        response = r.json()
                    except ValueError as e:
                        print("Error decoding JSON:", e, url)
                        return index, None

                # Handle text/html content
                elif 'text/html' in content_type:
                    try:
                        # Attempt to parse the HTML body as JSON
                        response_text = r.text
                        response = json.loads(response_text)
                    except ValueError as e:
                        print("Error decoding JSON from HTML content:", e, url)
                        return index, None

                else:
                    print("Final response is non-JSON content:", r.url)
                    return index, None

            except requests.exceptions.RequestException as e:
                print("Request error:", e)
            except Exception as e:
                print("Unexpected error:", e)

        return index, response

    def process_downloads(self):
        if debugs:
            print("*** process_downloads ***")

        threads = min(len(self.url_list), 10)

        glob.active_playlist["data"]["live_categories"] = []
        glob.active_playlist["data"]["vod_categories"] = []
        glob.active_playlist["data"]["series_categories"] = []

        if hasConcurrent or hasMultiprocessing:
            if hasConcurrent:
                try:
                    from concurrent.futures import ThreadPoolExecutor
                    with ThreadPoolExecutor(max_workers=threads) as executor:
                        results = list(executor.map(self.download_url, self.url_list))
                except Exception as e:
                    print("Concurrent execution error:", e)

            elif hasMultiprocessing:
                try:
                    from multiprocessing.pool import ThreadPool
                    pool = ThreadPool(threads)
                    results = pool.imap_unordered(self.download_url, self.url_list)
                    pool.close()
                    pool.join()
                except Exception as e:
                    print("Multiprocessing execution error:", e)

            for index, response in results:
                if response:
                    if index == 0:
                        if "user_info" in response:
                            glob.active_playlist.update(response)
                        else:
                            glob.active_playlist["user_info"] = {}
                    if index == 1:
                        glob.active_playlist["data"]["live_categories"] = response
                    if index == 2:
                        glob.active_playlist["data"]["vod_categories"] = response
                    if index == 3:
                        glob.active_playlist["data"]["series_categories"] = response
                    if index == 4:
                        glob.active_playlist["data"]["customsids"] = any(normalize_custom_sid(item.get("custom_sid")) for item in response)

        else:
            for url in self.url_list:
                result = self.download_url(url)
                index = result[0]
                response = result[1]
                if response:
                    if index == 0:
                        if "user_info" in response:
                            glob.active_playlist.update(response)
                        else:
                            glob.active_playlist["user_info"] = {}
                    if index == 1:
                        glob.active_playlist["data"]["live_categories"] = response
                    if index == 2:
                        glob.active_playlist["data"]["vod_categories"] = response
                    if index == 3:
                        glob.active_playlist["data"]["series_categories"] = response
                    if index == 4:
                        glob.active_playlist["data"]["customsids"] = any(normalize_custom_sid(item.get("custom_sid")) for item in response)

        glob.active_playlist["data"]["live_streams"] = []
        self.writeJsonFile()

    def writeJsonFile(self):
        if debugs:
            print("*** writeJsonFile ***")

        with open(self.playlists_json, "r") as f:
            playlists_all = json.load(f)

        playlists_all[glob.current_selection] = glob.active_playlist

        with open(self.playlists_json, "w") as f:
            json.dump(playlists_all, f, indent=4)

    def createSetup(self, data=None):
        if debugs:
            print("*** createSetup ***")

        self["x_title"].setText("")
        self["x_description"].setText("")

        if self.level == 1:
            self.getCategories()
            if glob.active_playlist["data"]["customsids"] is True:
                try:
                    self.timer_conn = self.timer.timeout.connect(self.xmltvCheckData)
                except:
                    try:
                        self.timer.callback.append(self.xmltvCheckData)
                    except:
                        self.xmltvCheckData()
                self.timer.start(50, True)

        else:
            self.getLevel2()

        self.buildLists()

    def buildLists(self):
        if debugs:
            print("*** buildLists ***")

        if self.level == 1:
            self.buildList1()
        else:
            self.buildList2()

        self.resetButtons()
        self.selectionChanged()

    def getCategories(self):
        if debugs:
            print("*** getCategories **")

        self.list1 = []
        self.prelist = []

        currentPlaylist = glob.active_playlist
        currentCategoryList = currentPlaylist.get("data", {}).get("live_categories", [])
        currentHidden = set(currentPlaylist.get("player_info", {}).get("livehidden", []))

        hiddenfavourites = "-1" in currentHidden
        hiddenrecent = "-2" in currentHidden
        hidden = "0" in currentHidden

        i = 0

        self.prelist.extend([
            [i, _("FAVOURITES"), "-1", hiddenfavourites],
            [i + 1, _("RECENTLY WATCHED"), "-2", hiddenrecent],
            [i + 2, _("ALL"), "0", hidden]
        ])

        for index, item in enumerate(currentCategoryList, start=len(self.prelist)):
            if not isinstance(item, dict):
                continue

            category_name = item.get("category_name", "No category")
            category_id = item.get("category_id", "999999")
            hidden = category_id in currentHidden
            self.list1.append([index, str(category_name), str(category_id), hidden])

        glob.originalChannelList1 = self.list1[:]

    def getLevel2(self):
        if debugs:
            print("*** getLevel2 ***")

        if self.chosen_category == "favourites":
            response = glob.active_playlist["player_info"].get("livefavourites", [])
        elif self.chosen_category == "recents":
            response = glob.active_playlist["player_info"].get("liverecents", [])
        else:
            response = self.downloadApiData(glob.nextlist[-1]["next_url"])

        player_info = glob.active_playlist.get("player_info", {})

        if "livefavourites" not in player_info:
            player_info["livefavourites"] = []

        fav_set = set(str(x.get("stream_id", "")) for x in player_info.get("livefavourites", []) if x.get("stream_id", ""))

        if "channelshidden" not in player_info:
            player_info["channelshidden"] = []

        channelshidden_set = set(str(x) for x in player_info.get("channelshidden", []) if x != "")

        if "livehidden" not in player_info:
            player_info["livehidden"] = []

        livehidden_set = set(str(x) for x in player_info.get("livehidden", []) if x != "")

        self.list2 = []

        if response:
            for index, channel in enumerate(response):
                name = str(channel.get("name", ""))

                if not name or name == "None":
                    continue

                if name and '\" ' in name:
                    parts = name.split('\" ', 1)
                    if len(parts) > 1:
                        name = parts[0]

                # restyle bouquet markers
                if "stream_type" in channel and channel["stream_type"] and channel["stream_type"] != "live":
                    name = re.sub(r"_", "", re.sub(self._re_bouquet_marker, "", name))
                    name = "** " + str(name) + " **"

                stream_id = channel.get("stream_id", "")
                if not stream_id:
                    continue

                hidden = str(stream_id) in channelshidden_set

                stream_icon = str(channel.get("stream_icon", ""))

                if stream_icon and stream_icon.startswith("http"):
                    if stream_icon.startswith("https://vignette.wikia.nocookie.net/tvfanon6528"):
                        if "scale-to-width-down" not in stream_icon:
                            stream_icon = str(stream_icon) + "/revision/latest/scale-to-width-down/220"
                else:
                    stream_icon = ""

                epg_channel_id = str(channel.get("epg_channel_id", ""))
                if epg_channel_id and "&" in epg_channel_id:
                    epg_channel_id = epg_channel_id.replace("&", "&amp;")

                added = str(channel.get("added", "0"))

                category_id = str(channel.get("category_id", ""))
                if self.chosen_category == "all" and str(category_id) in livehidden_set:
                    continue

                try:
                    bouquet_id1 = int(stream_id) // 65535
                    bouquet_id2 = int(stream_id) - int(bouquet_id1 * 65535)
                except:
                    continue

                service_ref = "1:0:1:" + str(format(bouquet_id1, "x")) + ":" + str(format(bouquet_id2, "x")) + ":" + str(format(self.unique_ref, "x")) + ":0:0:0:0:http%3a//example.m3u8"

                custom_sid = normalize_custom_sid(channel.get("custom_sid"))
                if custom_sid:
                    service_ref = custom_sid + ":0:0:0:http%3a//example.m3u8"

                next_url = "{}/live/{}/{}/{}.{}".format(self.host, self.username, self.password, stream_id, self.output)

                favourite = str(stream_id) in fav_set

                """
                0 = index
                1 = name
                2 = stream_id
                3 = stream_icon
                4 = epg_channel_id
                5 = add
                6 = category_id
                7 = custom_sid
                8 = service_ref
                9 = nowtime
                10 = nowTitle
                11 = nowDescription
                12 = nexttime
                13 = nextTitle
                14 = nextDesc
                15 = next_url
                16 = favourite
                17 = watched
                18 = hidden
                19 = nowunixtime
                20 = nextunixtime
                """

                self.list2.append([
                    index,
                    str(name),
                    str(stream_id),
                    str(stream_icon),
                    str(epg_channel_id),
                    str(added),
                    str(category_id),
                    str(custom_sid),
                    str(service_ref),
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    str(next_url),
                    favourite,
                    False,
                    hidden,
                    None,
                    None
                ])

        glob.originalChannelList2 = self.list2[:]

    def downloadApiData(self, url):
        if debugs:
            print("*** downloadApiData ***")

        retries = Retry(total=1, backoff_factor=1)
        adapter = HTTPAdapter(max_retries=retries)

        with requests.Session() as http:
            http.mount("http://", adapter)
            http.mount("https://", adapter)

            try:
                response = http.get(url, headers=hdr, timeout=(10, 30), verify=False)
                response.raise_for_status()

                if response.status_code == requests.codes.ok:
                    try:
                        if pythonVer == 3:
                            return clean_names(response.json())
                        else:
                            return response.json()
                    except ValueError:
                        print("JSON decoding failed.")
                        return None
            except Exception as e:
                print("Error occurred during API data download:", e)
                self.session.open(MessageBox, _("Server error or invalid link."), MessageBox.TYPE_ERROR, timeout=3)
                return None

    def xmltvCheckData(self):
        if debugs:
            print("*** xmltvCheckData ***")

        safeName = re.sub(r'[\'\<\>\:\"\/\\\|\?\*\(\)\[\]]', "_", str(glob.active_playlist["playlist_info"]["name"]))
        safeName = re.sub(r" +", "_", safeName)  # Combine multiple spaces into one underscore
        safeName = re.sub(r"_+", "_", safeName)  # Replace multiple underscores with a single underscore

        filepath = "/etc/epgimport/"
        filename = "xstreamity.sources.xml"
        sourcepath = os.path.join(filepath, filename)
        epgfilename = "xstreamity.{}.channels.xml".format(safeName)
        channelpath = os.path.join(filepath, epgfilename)

        if (not os.path.exists(sourcepath)) or (not os.path.exists(channelpath)):
            self.downloadXMLTVdata()

        else:
            # check file creation times - refresh if older than 4 hours.
            try:
                nowtime = time.time()
                channelmodified = os.path.getctime(channelpath)
                if (int(nowtime) - int(channelmodified)) > 14400:
                    self.downloadXMLTVdata()
            except Exception as e:
                print(e)

    def buildList1(self):
        if debugs:
            print("*** buildList1 ***")

        self["key_epg"].setText("")
        self.hideEPG()
        self.xmltvdownloaded = False

        if self["key_blue"].getText() != _("Reset Search"):
            self.pre_list = [buildCategoryList(x[0], x[1], x[2], x[3], self._px_more) for x in self.prelist if not x[3]]
        else:
            self.pre_list = []

        self.main_list = [buildCategoryList(x[0], x[1], x[2], x[3], self._px_more) for x in self.list1 if not x[3]]

        self["main_list"].setList(self.pre_list + self.main_list)

        if self["main_list"].getCurrent() and glob.nextlist[-1]["index"] != 0:
            self["main_list"].setIndex(glob.nextlist[-1]["index"])

    def buildList2(self):
        if debugs:
            print("*** buildList2 ***")

        """
        0 = index
        1 = name
        2 = stream_id
        3 = stream_icon
        4 = epg_channel_id
        5 = add
        6 = category_id
        7 = custom_sid
        8 = service_ref
        9 = nowtime
        10 = nowTitle
        11 = nowDescription
        12 = nexttime
        13 = nextTitle
        14 = nextDesc
        15 = next_url
        16 = favourite
        17 = watched
        18 = hidden
        19 = nowunixtime
        20 = nextunixtime
        """

        if self.chosen_category == "favourites":
            self.main_list = [
                buildLiveStreamList(
                    x[0], x[1], x[2], x[3], x[15], x[16], x[17], x[18], x[8],
                    self._px_play, self._px_fav, self._px_watching
                )
                for x in self.list2 if x[16] is True
            ]
            self.epglist = [buildEPGListEntry(x[0], x[1], x[9], x[10], x[11], x[12], x[13], x[14], x[18], x[19], x[20]) for x in self.list2 if x[16] is True]
        else:
            self.main_list = [
                buildLiveStreamList(
                    x[0], x[1], x[2], x[3], x[15], x[16], x[17], x[18], x[8],
                    self._px_play, self._px_fav, self._px_watching
                )
                for x in self.list2 if x[18] is False
            ]
            self.epglist = [buildEPGListEntry(x[0], x[1], x[9], x[10], x[11], x[12], x[13], x[14], x[18], x[19], x[20]) for x in self.list2 if x[18] is False]

        self["main_list"].setList(self.main_list)
        self["epg_list"].setList(self.epglist)
        if self.main_list:
            self.showEPG()

        if self["main_list"].getCurrent() and glob.nextlist[-1]["index"] != 0:
            self["main_list"].setIndex(glob.nextlist[-1]["index"])

    def resetButtons(self):
        if debugs:
            print("*** resetButtons ***")

        if glob.nextlist[-1]["filter"]:
            self["key_yellow"].setText(self.sortText)
            self["key_blue"].setText(_("Reset Search"))
            self["key_menu"].setText("")
        else:
            if self.chosen_category == "recents":
                self["key_blue"].setText(_("Delete"))
            else:
                self["key_blue"].setText(_("Search"))

            if not glob.nextlist[-1]["sort"]:
                self.sortText = _("Sort: A-Z")
                glob.nextlist[-1]["sort"] = self.sortText

            self["key_yellow"].setText(_(glob.nextlist[-1]["sort"]))

            self["key_menu"].setText("+/-")

            if self.chosen_category == "favourites" or self.chosen_category == "recents":
                self["key_menu"].setText("")

    def stopStream(self):
        if debugs:
            print("*** stopStream ***")

        current_playing_ref = glob.currentPlayingServiceRefString
        new_playing_ref = glob.newPlayingServiceRefString

        if current_playing_ref:
            if current_playing_ref and new_playing_ref and current_playing_ref != new_playing_ref:
                currently_playing_service = self.session.nav.getCurrentlyPlayingServiceReference()
                if currently_playing_service:
                    self.session.nav.stopService()

                self.session.nav.playService(eServiceReference(current_playing_ref))
                glob.newPlayingServiceRefString = current_playing_ref
        else:
            self.session.nav.stopService()

    def selectionChanged(self):
        if debugs:
            print("*** selectionChanged ***")

        current_item = self["main_list"].getCurrent()
        if current_item:
            channel_title = current_item[0]
            current_index = self["main_list"].getIndex()
            glob.currentchannellistindex = current_index
            glob.nextlist[-1]["index"] = current_index

            position = current_index + 1
            position_all = len(self.pre_list) + len(self.main_list) if self.level == 1 else len(self.main_list)
            page = (position - 1) // self.itemsperpage + 1
            page_all = (position_all + self.itemsperpage - 1) // self.itemsperpage

            self["page"].setText(_("Page: ") + "{}/{}".format(page, page_all))
            self["listposition"].setText("{}/{}".format(position, position_all))

            parts = []

            if self.main_title:
                parts.append(self.main_title)

            if self.group_title:
                parts.append(self.group_title)

            if channel_title:
                parts.append(channel_title)

            self["main_title"].setText(": ".join(parts))

            self.loadBlankImage()

            if self.level == 2:
                if not self.showingshortEPG:
                    self["epg_list"].setIndex(current_index)

                    if not self.xmltvdownloaded and os.path.isfile(self.epgjsonfile):
                        self.xmltvdownloaded = True
                        self.addEPG()
                    else:
                        self.refreshEPGInfo()

                if cfg.channelpicons.value:
                    self._stopTimerImage()
                    self.timerImage.start(250, True)

        else:
            position = 0
            position_all = 0
            page = 0
            page_all = 0

            self["page"].setText(_("Page: ") + "{}/{}".format(page, page_all))
            self["listposition"].setText("{}/{}".format(position, position_all))
            self["key_yellow"].setText("")
            self["key_blue"].setText("")
            self.hideEPG()

    def downloadImage(self):
        if debugs:
            print("*** downloadImage ***")

        if not self["main_list"].getCurrent():
            self.loadDefaultImage()
            return

        # Clear immediately so previous image doesn't remain if new fails
        self.loadBlankImage()

        # bump request id so stale callbacks can be ignored (zap protection)
        try:
            self._picon_req_id += 1
        except:
            self._picon_req_id = 1

        req_id = self._picon_req_id

        desc_image = ""
        try:
            desc_image = self["main_list"].getCurrent()[5]
        except:
            desc_image = ""

        if not desc_image or str(desc_image).lower() == "n/a":
            self.loadDefaultImage()
            return

        if not desc_image.startswith(("http://", "https://")):
            self.loadDefaultImage()
            return

        fd = None
        temp = None

        try:
            fd, temp = tempfile.mkstemp(prefix="xst_live_picon_", suffix=".png", dir=dir_tmp)
            try:
                os.close(fd)
            except:
                pass

            parsed = urlparse(desc_image)
            domain = parsed.hostname
            scheme = parsed.scheme

            url = desc_image
            if pythonVer == 3:
                try:
                    url = desc_image.encode()
                except:
                    url = desc_image

            def _cleanup_temp():
                try:
                    if temp and os.path.exists(temp):
                        os.remove(temp)
                except:
                    pass

            def _ok(_data=None):
                # ignore stale callback if user moved again
                if getattr(self, "_picon_req_id", 0) != req_id:
                    _cleanup_temp()
                    return

                self.resizeImage(temp, req_id=req_id)

            def _err(_failure=None):
                if getattr(self, "_picon_req_id", 0) != req_id:
                    _cleanup_temp()
                    return

                _cleanup_temp()
                self.loadDefaultImage()

            if scheme == "https" and sslverify:
                sniFactory = SNIFactory(domain)
                d = downloadPage(url, temp, sniFactory, timeout=2)
            else:
                d = downloadPage(url, temp, timeout=2)

            d.addCallback(_ok)
            d.addErrback(_err)

        except Exception:
            try:
                if fd:
                    os.close(fd)
            except:
                pass

            try:
                if temp and os.path.exists(temp):
                    os.remove(temp)
            except:
                pass

            self.loadDefaultImage()

    def loadBlankImage(self, data=None):
        if debugs:
            print("*** loadBlankImage ***")

        if self["picon"].instance:
            self["picon"].instance.setPixmapFromFile(os.path.join(common_path, "picon_blank.png"))

    def loadDefaultImage(self, data=None):
        if debugs:
            print("*** loadDefaultImage ***")

        if self["picon"].instance:
            self["picon"].instance.setPixmapFromFile(os.path.join(common_path, "picon.png"))

    def resizeImage(self, original, req_id=None):
        if debugs:
            print("*** resizeImage ***", original, req_id)

        if req_id is not None and getattr(self, "_picon_req_id", 0) != req_id:
            try:
                if original and os.path.exists(original):
                    os.remove(original)
            except:
                pass
            return

        size = self.picon_size
        if os.path.exists(original):
            im = None
            try:
                im = Image.open(original)
                if im.mode != "RGBA":
                    im = im.convert("RGBA")

                if im.size[0] == 0 or im.size[1] == 0:
                    raise ValueError("Image has zero dimension")
                ratio = min(size[0] / float(im.size[0]), size[1] / float(im.size[1]))
                new_size = (int(im.size[0] * ratio), int(im.size[1] * ratio))
                try:
                    im = im.resize(new_size, Image.Resampling.LANCZOS)
                except:
                    im = im.resize(new_size, Image.ANTIALIAS)

                bg = Image.new("RGBA", size, (255, 255, 255, 0))
                left = (size[0] - im.size[0]) // 2
                top = (size[1] - im.size[1]) // 2
                bg.paste(im, (left, top), mask=im)
                bg.save(original, "PNG")

                if self["picon"].instance:
                    self["picon"].instance.setPixmapFromFile(original)

            except Exception as e:
                print("Error resizing image:", e)
                self.loadDefaultImage()
            finally:
                if im is not None:
                    try:
                        im.close()
                    except:
                        pass

            try:
                os.remove(original)
            except:
                pass
        else:
            self.loadDefaultImage()

    def goUp(self):
        if debugs:
            print("*** goUp ***")

        instance = self.selectedlist.master.master.instance
        instance.moveSelection(instance.moveUp)
        self.selectionChanged()

    def goDown(self):
        if debugs:
            print("*** goDown ***")

        instance = self.selectedlist.master.master.instance
        instance.moveSelection(instance.moveDown)
        self.selectionChanged()

    def pageUp(self):
        if debugs:
            print("*** pageUp ***")

        instance = self.selectedlist.master.master.instance
        instance.moveSelection(instance.pageUp)
        self.selectionChanged()

    def pageDown(self):
        if debugs:
            print("*** pageDown ***")

        instance = self.selectedlist.master.master.instance
        instance.moveSelection(instance.pageDown)
        self.selectionChanged()

    # button 0
    def reset(self):
        if debugs:
            print("*** reset ***")

        self.selectedlist.setIndex(0)
        self.selectionChanged()

    def sort(self):
        if debugs:
            print("*** sort ***")

        current_sort = self["key_yellow"].getText()
        if not current_sort:
            return

        if glob.nextlist[-1]["filter"]:
            activelist = glob.originalChannelList1[:] if self.level == 1 else glob.originalChannelList2[:]
            activelist = [channel for channel in activelist if str(self.filterresult).lower() in str(channel[1]).lower()]
        else:
            activelist = self.list1 if self.level == 1 else self.list2

        sortlist = [_("Sort: A-Z"), _("Sort: Z-A")]
        if self.level == 1:
            sortlist.append(_("Sort: Original"))
        else:
            sortlist.extend([_("Sort: Added"), _("Sort: Original")])

        for index, item in enumerate(sortlist):
            if str(item) == str(self.sortText):
                self.sortindex = index
                break

        if self["main_list"].getCurrent():
            self["main_list"].setIndex(0)

        if current_sort == _("Sort: A-Z"):
            activelist.sort(key=lambda x: x[1].lower(), reverse=False)

        elif current_sort == _("Sort: Z-A"):
            activelist.sort(key=lambda x: x[1].lower(), reverse=True)

        elif current_sort == _("Sort: Added"):
            if self.level != 1:
                activelist.sort(key=lambda x: x[1].lower(), reverse=False)
                activelist.sort(key=lambda x: (x[5] or ""), reverse=True)

        elif current_sort == _("Sort: Original"):
            activelist.sort(key=lambda x: x[0], reverse=False)

        next_sort_type = next(islice(cycle(sortlist), self.sortindex + 1, None))
        self.sortText = str(next_sort_type)

        self["key_yellow"].setText(self.sortText)
        glob.nextlist[-1]["sort"] = self["key_yellow"].getText()

        if self.level == 1:
            self.list1 = activelist
        else:
            self.list2 = activelist

        self.buildLists()

    def search(self, result=None):
        if debugs:
            print("*** search ***")

        if not self["key_blue"].getText():
            return

        current_filter = self["key_blue"].getText()

        if current_filter == _("Reset Search"):
            self.resetSearch()

        elif current_filter == _("Delete"):
            self.deleteRecent()

        else:
            self.session.openWithCallback(self.filterChannels, VirtualKeyBoard, title=_("Filter this category..."), text=self.searchString)

    def deleteRecent(self):
        if debugs:
            print("*** deleteRecent ***")

        current_item = self["main_list"].getCurrent()
        if current_item:
            stream_id = str(current_item[4])

            if not os.path.exists(self.playlists_json):
                self.playlists_all = []
            else:
                with open(self.playlists_json, "r") as f:
                    try:
                        self.playlists_all = json.load(f)
                    except Exception:
                        os.remove(self.playlists_json)

            glob.active_playlist["player_info"]["liverecents"] = [
                recent for recent in glob.active_playlist["player_info"].get("liverecents", [])
                if str(recent.get("stream_id", "")) != stream_id
            ]
            self.hideEPG()

            if self.playlists_all:
                for idx, playlists in enumerate(self.playlists_all):
                    if playlists["playlist_info"]["domain"] == glob.active_playlist["playlist_info"]["domain"] and playlists["playlist_info"]["username"] == glob.active_playlist["playlist_info"]["username"] and playlists["playlist_info"]["password"] == glob.active_playlist["playlist_info"]["password"]:
                        self.playlists_all[idx] = glob.active_playlist
                        break

            with open(self.playlists_json, "w") as f:
                json.dump(self.playlists_all, f, indent=4)

            self.list2 = [channel for channel in self.list2 if str(channel[2]) != stream_id]
            glob.originalChannelList2 = [
                channel for channel in glob.originalChannelList2 if str(channel[2]) != stream_id
            ]
            self.buildLists()

    def filterChannels(self, result=None):
        if debugs:
            print("*** filterChannels ***")

        if result:
            self.filterresult = result
            glob.nextlist[-1]["filter"] = self.filterresult
            self.searchString = result
            activelist = self.list1 if self.level == 1 else self.list2
            activelist = [channel for channel in activelist if str(result).lower() in str(channel[1]).lower()]

            if not activelist:
                self.searchString = ""
                self.session.openWithCallback(self.search, MessageBox, _("No results found."), type=MessageBox.TYPE_ERROR, timeout=5)
            else:
                self._pre_search_sort = self["key_yellow"].getText()
                activelist.sort(key=lambda x: x[1].lower(), reverse=False)
                self.sortText = _("Sort: Z-A")
                glob.nextlist[-1]["sort"] = self.sortText

                if self.level == 1:
                    self.list1 = activelist
                else:
                    self.list2 = activelist

                self["key_blue"].setText(_("Reset Search"))
                self["key_yellow"].setText(_("Sort: A-Z"))

                self.buildLists()

    def resetSearch(self):
        if debugs:
            print("*** resetSearch ***")

        self["key_blue"].setText(_("Search"))

        if self.level == 1:
            self.list1 = glob.originalChannelList1[:]
        else:
            self.list2 = glob.originalChannelList2[:]

        self.filterresult = ""
        glob.nextlist[-1]["filter"] = self.filterresult

        self.sortText = getattr(self, "_pre_search_sort", self.sortText)
        glob.nextlist[-1]["sort"] = self.sortText
        self["key_yellow"].setText(self.sortText)

        self.buildLists()

    def pinEntered(self, result=None):
        if debugs:
            print("*** pinEntered ***")

        if not result:
            self.pin = False
            self.session.open(MessageBox, _("Incorrect pin code."), type=MessageBox.TYPE_ERROR, timeout=5)

        if self.pin is True:
            if pythonVer == 2:
                glob.pintime = int(time.mktime(datetime.now().timetuple()))
            else:
                glob.pintime = int(datetime.timestamp(datetime.now()))

            self.next()
        else:
            return

    def parentalCheck(self):
        if debugs:
            print("*** parentalCheck ***")

        self.pin = True
        nowtime = int(time.mktime(datetime.now().timetuple())) if pythonVer == 2 else int(datetime.timestamp(datetime.now()))

        if self.level == 1 and self["main_list"].getCurrent():

            current_title = str(self["main_list"].getCurrent()[0])

            if current_title == "ALL" or current_title == _("ALL"):
                glob.adultChannel = True

            elif "sport" in current_title.lower():
                glob.adultChannel = False

            elif any(keyword in current_title.lower() for keyword in self.adult_keywords):
                glob.adultChannel = True

            else:
                glob.adultChannel = False

            if cfg.adult.value and nowtime - int(glob.pintime) > 900 and glob.adultChannel:
                from Screens.InputBox import PinInput
                self.session.openWithCallback(
                    self.pinEntered,
                    PinInput,
                    pinList=[cfg.adultpin.value],
                    triesEntry=cfg.retries.adultpin,
                    title=_("Please enter the parental control pin code"),
                    windowTitle=_("Enter pin code")
                )
            else:
                self.next()
        else:
            self.next()

    def next(self):
        if debugs:
            print("*** next ***")

        if self["main_list"].getCurrent():
            current_index = self["main_list"].getIndex()
            glob.nextlist[-1]["index"] = current_index

            if glob.currentchannellist is not self.main_list:
                glob.currentchannellist = self.main_list[:]

            glob.currentchannellistindex = current_index
            self.group_title = self["main_list"].getCurrent()[0]

            if self.level == 1:
                if self.list1:
                    category_id = self["main_list"].getCurrent()[3]

                    next_url = "{0}&action=get_live_streams&category_id={1}".format(self.player_api, category_id)
                    self.chosen_category = ""

                    if category_id == "0":
                        next_url = "{0}&action=get_live_streams".format(self.player_api)
                        self.chosen_category = "all"

                    elif category_id == "-1":
                        self.chosen_category = "favourites"

                    elif category_id == "-2":
                        self.chosen_category = "recents"

                    self.level += 1
                    self["main_list"].setIndex(0)
                    self["category_actions"].setEnabled(False)
                    self["channel_actions"].setEnabled(True)
                    self["menu_actions"].setEnabled(False)
                    self["key_yellow"].setText(_("Sort: A-Z"))

                    glob.nextlist.append({"next_url": next_url, "index": 0, "level": self.level, "sort": self["key_yellow"].getText(), "filter": ""})

                    self.createSetup()
                else:
                    self.createSetup()
            else:
                if self.list2:
                    from . import liveplayer
                    glob.currentepglist = self.epglist[:]

                    if self.selectedlist == self["epg_short_list"]:
                        self.shortEPG()

                    streamtype = glob.active_playlist["player_info"]["livetype"]
                    next_url = self["main_list"].getCurrent()[3]
                    stream_id = self["main_list"].getCurrent()[4]

                    if str(os.path.splitext(next_url)[-1]) == ".m3u8":
                        if streamtype == "1":
                            streamtype = "4097"

                    service_ref = self["main_list"].getCurrent()[7]
                    playing_ref = build_playing_service_ref(service_ref, streamtype, next_url)
                    if playing_ref:
                        self.reference = eServiceReference(playing_ref)
                    else:
                        self.reference = eServiceReference(int(streamtype), 0, str(next_url))
                    self.reference.setName(glob.currentchannellist[glob.currentchannellistindex][0])

                    def update_channel_icons_and_list():
                        for channel in self.list2:
                            channel[17] = (channel[2] == stream_id)

                        if self.chosen_category == "favourites":
                            self.main_list = [
                                buildLiveStreamList(
                                    x[0], x[1], x[2], x[3], x[15], x[16], x[17], x[18], x[8],
                                    self._px_play, self._px_fav, self._px_watching
                                )
                                for x in self.list2 if x[16] is True
                            ]
                        else:
                            self.main_list = [
                                buildLiveStreamList(
                                    x[0], x[1], x[2], x[3], x[15], x[16], x[17], x[18], x[8],
                                    self._px_play, self._px_fav, self._px_watching
                                )
                                for x in self.list2 if x[18] is False
                            ]

                        self["main_list"].setList(self.main_list)
                        if self["main_list"].getCurrent() and glob.nextlist[-1]["index"] != 0:
                            self["main_list"].setIndex(glob.nextlist[-1]["index"])

                    playing = self.session.nav.getCurrentlyPlayingServiceReference()
                    playing_ref = ""

                    if playing:
                        playing_ref = playing.toString()

                    if cfg.livepreview.value is True:
                        if playing_ref != self.reference.toString():
                            try:
                                self.session.nav.playService(self.reference)
                            except Exception as e:
                                print(e)

                            nowref = self.session.nav.getCurrentlyPlayingServiceReference()
                            if nowref:
                                glob.newPlayingServiceRef = nowref
                                glob.newPlayingServiceRefString = nowref.toString()

                            update_channel_icons_and_list()
                        else:
                            self.session.openWithCallback(self.reload, liveplayer.XStreamity_StreamPlayer, str(next_url), str(streamtype))
                    else:
                        # self.session.nav.playService(self.reference)
                        self.session.openWithCallback(self.reload, liveplayer.XStreamity_StreamPlayer, str(next_url), str(streamtype))

                    self["category_actions"].setEnabled(False)

                else:
                    self.createSetup()

    def reload(self):
        if debugs:
            print("*** reload ***")

        stream_id = ""

        try:
            stream_id = glob.currentchannellist[glob.currentchannellistindex][4]
        except:
            pass

        self.setWatchingIcon(stream_id)
        self.setIndex()
        self.selectionChanged()
        self.downloadImage()

    def setWatchingIcon(self, stream_id):
        if debugs:
            print("*** setWatchingIcon ***")

        if self["main_list"].getCurrent() and self.list2:
            stream_id = str(stream_id)

            for channel in self.list2:
                channel[17] = str(channel[2]) == stream_id

            if self.chosen_category == "favourites":
                self.main_list = [
                    buildLiveStreamList(
                        x[0], x[1], x[2], x[3], x[15], x[16], x[17], x[18], x[8],
                        self._px_play, self._px_fav, self._px_watching
                    )
                    for x in self.list2 if x[16] is True
                ]
            else:
                self.main_list = [
                    buildLiveStreamList(
                        x[0], x[1], x[2], x[3], x[15], x[16], x[17], x[18], x[8],
                        self._px_play, self._px_fav, self._px_watching
                    )
                    for x in self.list2 if x[18] is False
                ]

            self["main_list"].setList(self.main_list)

    def setIndex(self, data=None):
        if debugs:
            print("*** setIndex ***")

        if self["main_list"].getCurrent():
            self["main_list"].setIndex(glob.currentchannellistindex)
            self["epg_list"].setIndex(glob.currentchannellistindex)
            self.xmltvdownloaded = False

    def back(self, data=None):
        if debugs:
            print("*** back ***")

        if cfg.interface.value == "xklass":
            try:
                self.closeChoiceBoxDialog()
            except Exception as e:
                print(e)

        self._stopTimerImage()

        self.chosen_category = ""
        self.group_title = ""

        if self.selectedlist == self["epg_short_list"]:
            self.shortEPG()
            return

        try:
            os.remove(os.path.join(dir_tmp, "liveepg.xml"))
        except:
            pass

        if glob.nextlist:
            glob.nextlist.pop()

        if not glob.nextlist:
            self.stopStream()
            self.close()
        else:
            self["x_title"].setText("")
            self["x_description"].setText("")

            if cfg.stopstream.value:
                self.stopStream()

            self.level -= 1

            self["category_actions"].setEnabled(True)
            self["channel_actions"].setEnabled(False)
            self["menu_actions"].setEnabled(False)

            self.buildLists()

    def refreshHidden(self, data=None):
        # Update flags in place: reloading would discard the temporary sort/filter.
        settings = {1: ('livehidden', 3), 2: ('channelshidden', 18)}
        list_key, hidden_index = settings[self.level]
        hidden_ids = set(str(value) for value in
                         glob.active_playlist["player_info"].get(list_key, []))
        rows = getattr(self, "list%d" % self.level)
        if self.level == 1:
            rows = self.prelist + rows
        for row in rows:
            row[hidden_index] = str(row[2]) in hidden_ids
        self.buildLists()

    def showHiddenList(self):
        if debugs:
            print("*** showHiddenList ***")

        if self["key_menu"].getText() and self["main_list"].getCurrent():
            from . import hidden
            current_list = self.prelist + self.list1 if self.level == 1 else self.list2
            if self.level == 1 or (self.level == 2 and self.chosen_category != "favourites" and self.chosen_category != "recents"):
                self.xmltvdownloaded = False
                self.session.openWithCallback(self.refreshHidden, hidden.XStreamity_HiddenCategories, "live", current_list, self.level)

    def favourite(self):
        if debugs:
            print("*** favourite ***")

        if not self["main_list"].getCurrent():
            return

        selected_id = str(self["main_list"].getCurrent()[4])
        # Displayed rows can exclude hidden items; resolve the backing row by ID.
        current_index = next((index for index, item in enumerate(self.list2)
                              if str(item[2]) == selected_id), None)
        if current_index is None:
            return
        favExists = False
        favStream_id = ""

        for fav in glob.active_playlist["player_info"]["livefavourites"]:
            if selected_id == str(fav["stream_id"]):
                favExists = True
                favStream_id = fav["stream_id"]
                break

        self.list2[current_index][16] = not favExists

        if favExists:
            glob.active_playlist["player_info"]["livefavourites"] = [x for x in glob.active_playlist["player_info"]["livefavourites"] if str(x["stream_id"]) != str(favStream_id)]
        else:
            newfavourite = {
                "name": self.list2[current_index][1],
                "stream_id": self.list2[current_index][2],
                "stream_icon": self.list2[current_index][3],
                "epg_channel_id": self.list2[current_index][4],
                "added": self.list2[current_index][5],
                "category_id": self.list2[current_index][6],
                "custom_sid": self.list2[current_index][7]
            }

            glob.active_playlist["player_info"]["livefavourites"].insert(0, newfavourite)

        with open(self.playlists_json, "r") as f:
            try:
                self.playlists_all = json.load(f)
            except Exception as e:
                print("Error loading playlists JSON:", e)
                os.remove(self.playlists_json)

        if self.playlists_all:
            for playlists in self.playlists_all:
                if (playlists["playlist_info"]["domain"] == glob.active_playlist["playlist_info"]["domain"]
                        and playlists["playlist_info"]["username"] == glob.active_playlist["playlist_info"]["username"]
                        and playlists["playlist_info"]["password"] == glob.active_playlist["playlist_info"]["password"]):
                    playlists.update(glob.active_playlist)
                    break

        with open(self.playlists_json, "w") as f:
            json.dump(self.playlists_all, f, indent=4)

        if self.chosen_category == "favourites":
            del self.list2[current_index]

        self.buildLists()

    def addEPG(self):
        if debugs:
            print("*** addEPG ***")

        if self["main_list"].getCurrent():
            now = time.time() + (self.epgtimeshift * 3600)

            self.epgcache = eEPGCache.getInstance()

            self.epgJson = self._get_epg_json()

            try:
                offset = int(glob.active_playlist["player_info"]["epgoffset"]) * 3600

                for channel in self.list2:
                    epg_channel_id = channel[4].lower()

                    if self.epgJson and epg_channel_id in self.epgJson:
                        channel_epg = self.epgJson[epg_channel_id]

                        for index, entry in enumerate(channel_epg):
                            if index + 1 < len(channel_epg):
                                next_el = channel_epg[index + 1]

                                if next_el == entry and index + 2 < len(channel_epg):
                                    next_el = channel_epg[index + 2]

                                start_ts = int(entry[0]) + offset
                                stop_ts = int(entry[1]) + offset

                                if start_ts < now and stop_ts > now:
                                    channel[9] = str(time.strftime("%H:%M", time.localtime(start_ts)))
                                    channel[10] = str(entry[2])
                                    channel[11] = str(entry[3])
                                    channel[19] = start_ts

                                    channel[12] = str(time.strftime("%H:%M", time.localtime(stop_ts)))
                                    channel[13] = str(next_el[2])
                                    channel[14] = str(next_el[3])
                                    channel[20] = stop_ts

                                    break
                    else:
                        self.eventslist = []
                        serviceref = channel[8]

                        events = ["IBDTEX", (serviceref, -1, -1, -1)]  # search next 12 hours
                        self.eventslist = [] if self.epgcache is None else self.epgcache.lookupEvent(events)

                        for i in range(len(self.eventslist)):
                            if self.eventslist[i][1] is not None:
                                self.eventslist[i] = (self.eventslist[i][0], self.eventslist[i][1], self.eventslist[i][2], self.eventslist[i][3], self.eventslist[i][4])

                        if self.eventslist:
                            if len(self.eventslist) > 0:
                                try:
                                    # start time
                                    if self.eventslist[0][1]:
                                        channel[9] = str(time.strftime("%H:%M", time.localtime(self.eventslist[0][1])))
                                        channel[19] = int(self.eventslist[0][1])

                                    # title
                                    if self.eventslist[0][3]:
                                        channel[10] = str(self.eventslist[0][3])

                                    # description
                                    if self.eventslist[0][4]:
                                        channel[11] = str(self.eventslist[0][4])

                                except Exception as e:
                                    print(e)

                        if len(self.eventslist) > 1:
                            try:
                                # next start time
                                if self.eventslist[1][1]:
                                    channel[12] = str(time.strftime("%H:%M", time.localtime(self.eventslist[1][1])))
                                    channel[20] = int(self.eventslist[1][1])

                                # next title
                                if self.eventslist[1][3]:
                                    channel[13] = str(self.eventslist[1][3])

                                # next description
                                if self.eventslist[1][4]:
                                    channel[14] = str(self.eventslist[1][4])
                            except Exception as e:
                                print(e)

                self.epglist = [buildEPGListEntry(x[0], x[1], x[9], x[10], x[11], x[12], x[13], x[14], x[18], x[19], x[20]) for x in self.list2 if x[18] is False]
                self["epg_list"].updateList(self.epglist)

                instance = self["epg_list"].master.master.instance
                instance.setSelectionEnable(0)
                self.xmltvdownloaded = True
                self.refreshEPGInfo()
            except Exception as e:
                print(e)

    def hideEPG(self):
        if debugs:
            print("*** hideEPG ***")

        self["epg_list"].setList([])
        self["picon"].hide()
        self["epg_bg"].hide()
        self["main_title"].setText("")
        self["x_title"].setText("")
        self["x_description"].setText("")
        self["progress"].hide()

    def showEPG(self):
        if debugs:
            print("*** showEPG ***")

        if self["main_list"].getCurrent():
            self["picon"].show()
            self["epg_bg"].show()
            self["progress"].show()

    def refreshEPGInfo(self):
        if debugs:
            print("*** refreshEPGInfo ***")

        current_item = self["epg_list"].getCurrent()
        if not current_item:
            return

        instance = self["epg_list"].master.master.instance
        instance.setSelectionEnable(1)

        titlenow = current_item[3]
        descriptionnow = current_item[4]
        startnowtime = current_item[2]
        startnexttime = current_item[5]
        startnowunixtime = current_item[9]
        startnextunixtime = current_item[10]

        if titlenow:
            nowTitle = "{} - {}  {}".format(startnowtime, startnexttime, titlenow)
            self["key_epg"].setText(_("Next Info"))
        else:
            nowTitle = ""
            self["key_epg"].setText("")
            instance.setSelectionEnable(0)

        self["x_title"].setText(nowTitle)
        self["x_description"].setText(descriptionnow)

        if startnowunixtime and startnextunixtime:
            self["progress"].show()

            now = int(time.time())
            total_time = startnextunixtime - startnowunixtime
            elapsed = now - startnowunixtime

            percent = int(elapsed / total_time * 100) if total_time > 0 else 0

            self["progress"].setValue(percent)
        else:
            self["progress"].hide()

    def nownext(self):
        if debugs:
            print("*** nownext ***")

        current_item = self["main_list"].getCurrent()
        if not current_item:
            return

        if self.level == 2 and self["key_epg"].getText() and self["epg_list"].getCurrent():
            startnowtime = self["epg_list"].getCurrent()[2]
            titlenow = self["epg_list"].getCurrent()[3]
            descriptionnow = self["epg_list"].getCurrent()[4]

            startnexttime = self["epg_list"].getCurrent()[5]
            titlenext = self["epg_list"].getCurrent()[6]
            descriptionnext = self["epg_list"].getCurrent()[7]

            if self["key_epg"].getText() == _("Next Info"):
                nextTitle = "Next {}: {}".format(startnexttime, titlenext)
                self["x_title"].setText(nextTitle)
                self["x_description"].setText(descriptionnext)
                self["key_epg"].setText(_("Now Info"))
            else:
                nowTitle = "{} - {}  {}".format(startnowtime, startnexttime, titlenow)
                self["x_title"].setText(nowTitle)
                self["x_description"].setText(descriptionnow)
                self["key_epg"].setText(_("Next Info"))

    def parse_datetime(self, datetime_str):
        time_formats = ["%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H-%M-%S", "%Y-%m-%d-%H:%M:%S", "%Y- %m-%d %H:%M:%S"]

        for time_format in time_formats:
            try:
                return datetime.strptime(datetime_str, time_format)
            except ValueError:
                pass
        return ""  # Return None if none of the formats match

    def shortEPG(self):
        if debugs:
            print("*** shortEPG ***")

        if self["main_list"].getCurrent():
            self.showingshortEPG = not self.showingshortEPG

            if self.showingshortEPG:
                self["key_menu"].setText("")

                current_index = self["main_list"].getIndex()
                glob.nextlist[-1]["index"] = current_index

                self["epg_list"].setList([])
                next_url = self["main_list"].getCurrent()[3]

                if self.level == 2:
                    try:
                        stream_id = next_url.rpartition("/")[-1].partition(".")[0]

                        url = "{}&action=get_simple_data_table&stream_id={}".format(self.player_api, stream_id)

                        retries = Retry(total=1, backoff_factor=1)
                        adapter = HTTPAdapter(max_retries=retries)

                        with requests.Session() as http:
                            http.mount("http://", adapter)
                            http.mount("https://", adapter)

                            try:
                                r = http.get(url, headers=hdr, timeout=(10, 20), verify=False)
                                r.raise_for_status()

                                if r.status_code == requests.codes.ok:
                                    response = r.json()
                            except Exception as e:
                                print("Error fetching short EPG:", e)
                                response = None

                        if response:
                            now = datetime.now()
                            self.epgshortlist = []
                            duplicatecheck = []

                            if "epg_listings" in response and response["epg_listings"]:
                                # print("*** epg_listings **", json.dumps(response["epg_listings"]))
                                for index, listing in enumerate(response["epg_listings"]):
                                    try:
                                        title = base64.b64decode(listing.get("title", "")).decode("utf-8")
                                        description = base64.b64decode(listing.get("description", "")).decode("utf-8")
                                        shift = int(glob.active_playlist["player_info"].get("serveroffset", 0))
                                        start = listing.get("start", "")
                                        end = listing.get("end", listing.get("stop", ""))

                                        start_datetime = self.parse_datetime(start)
                                        end_datetime = self.parse_datetime(end)

                                        if start_datetime and end_datetime:
                                            start_datetime += timedelta(hours=shift)
                                            end_datetime += timedelta(hours=shift)

                                            start_timestamp = int(time.mktime(start_datetime.timetuple()))
                                            stop_timestamp = int(time.mktime(end_datetime.timetuple()))
                                            epg_date_all = start_datetime.strftime("%a %d/%m")
                                            epg_time_all = "{} - {}".format(start_datetime.strftime("%H:%M"), end_datetime.strftime("%H:%M"))

                                            if [epg_date_all, epg_time_all] not in duplicatecheck and end_datetime >= now:
                                                duplicatecheck.append([epg_date_all, epg_time_all])
                                                self.epgshortlist.append(buildShortEPGListEntry(str(epg_date_all), str(epg_time_all), str(title), str(description), index, start_datetime, end_datetime, start_timestamp, stop_timestamp))
                                    except Exception as e:
                                        print("Error processing short EPG data:", e)

                            self["epg_short_list"].setList(self.epgshortlist)
                            instance = self["epg_short_list"].master.master.instance
                            instance.setSelectionEnable(1)

                            self["progress"].hide()
                            self["key_yellow"].setText("")
                            self["key_blue"].setText("")
                            self["key_epg"].setText("")

                            self.selectedlist = self["epg_short_list"]
                    except Exception as e:
                        print("Error fetching short EPG:", e)
            else:
                self["epg_short_list"].setList([])
                self.selectedlist = self["main_list"]
                self.buildLists()

    def displayShortEPG(self):
        if debugs:
            print("*** displayShortEPG ***")

        if self["epg_short_list"].getCurrent():
            title = str(self["epg_short_list"].getCurrent()[0])
            description = str(self["epg_short_list"].getCurrent()[3])
            timeall = str(self["epg_short_list"].getCurrent()[2])
            self["x_title"].setText(timeall + " " + title)
            self["x_description"].setText(description)

    # record button download video file
    def downloadStream(self, limitEvent=True):
        if debugs:
            print("*** downloadStream ***")

        from . import record
        current_index = self["main_list"].getIndex()
        begin = int(time.time())
        end = begin + 3600
        self.date = time.time()
        name = ""

        if len(self.epglist) > current_index:

            if self.epglist[current_index][3]:
                name = self.epglist[current_index][3]
            else:
                name = self.epglist[current_index][0]

            if self.epglist[current_index][10]:
                end = self.epglist[current_index][10]

        if self.showingshortEPG:
            current_index = self["epg_short_list"].getIndex()

            # print("*** self.epgshortlist[current_index][0] ***", self.epgshortlist[current_index][0])

            if self.epgshortlist[current_index][0]:
                name = self.epgshortlist[current_index][0]

            if self.epgshortlist[current_index][1]:
                self.date = self.epgshortlist[current_index][7]

            if self.epgshortlist[current_index][2]:
                begin = self.epgshortlist[current_index][7]
                end = self.epgshortlist[current_index][8]

        self.name = NoSave(ConfigText(default=name, fixed_size=False))
        self.starttime = NoSave(ConfigClock(default=begin))
        self.endtime = NoSave(ConfigClock(default=end))

        # print("*** name ***", name)
        # print("*** self.date ***", self.date)
        # print("*** begin ***", begin)
        # print("*** end ***", end)

        self.session.openWithCallback(self.RecordDateInputClosed, record.RecordDateInput, self.name, self.date, self.starttime, self.endtime)

    def RecordDateInputClosed(self, data=None):
        if debugs:
            print("*** RecordDateInputClosed ***")

        if data:
            begin = data[1]
            end = data[2]
            name = data[3]

            current_index = self["main_list"].getIndex()
            description = ""
            streamurl = self["main_list"].getCurrent()[3]
            streamtype = glob.active_playlist["player_info"]["livetype"]

            if str(os.path.splitext(streamurl)[-1]).lower() == ".m3u8":
                if streamtype == "1":
                    streamtype = "4097"

            if streamtype not in ("1", "4097"):
                streamtype = "4097"

            if self.epglist[current_index][4]:
                description = self.epglist[current_index][4]

            if self.showingshortEPG:
                current_index = self["epg_short_list"].getIndex()
                if self.epgshortlist[current_index][3]:
                    description = str(self.epgshortlist[current_index][3])

            eventid = int(streamurl.rpartition("/")[-1].partition(".")[0])

            self.reference = eServiceReference(int(streamtype), 0, streamurl)

            # switch channel to prevent multi active users
            """
            if self.session.nav.getCurrentlyPlayingServiceReference().toString() != self.reference.toString():
                self.session.nav.playService(self.reference)

                if self.session.nav.getCurrentlyPlayingServiceReference():
                    glob.newPlayingServiceRef = self.session.nav.getCurrentlyPlayingServiceReference()
                    glob.newPlayingServiceRefString = glob.newPlayingServiceRef.toString()
                    """

            # stop channel to prevent multi active users
            self.session.nav.stopService()

            if isinstance(self.reference, eServiceReference):
                serviceref = ServiceReference(self.reference)

            recording = RecordTimerEntry(serviceref, begin, end, name, description, eventid, dirname=str(cfg.downloadlocation.value))
            recording.dontSave = False

            simulTimerList = self.session.nav.RecordTimer.record(recording)

            if simulTimerList is None:  # no conflict
                recording.autoincrease = False
                self.session.open(MessageBox, _("Recording Timer Set."), MessageBox.TYPE_INFO, timeout=5)
            else:
                self.session.open(MessageBox, _("Recording Failed."), MessageBox.TYPE_WARNING)
        return

    def downloadXMLTVdata(self):
        if debugs:
            print("*** downloadXMLTVdata ***")

        if epgimporter is False:
            return

        url = str(self.player_api) + "&action=get_live_streams"
        tmpfd, tempfilename = tempfile.mkstemp()

        parsed = urlparse(url)
        domain = parsed.hostname
        scheme = parsed.scheme

        if pythonVer == 3:
            url = url.encode()

        if scheme == "https" and sslverify:
            sniFactory = SNIFactory(domain)
            downloadPage(url, tempfilename, sniFactory).addCallback(self.downloadComplete, tempfilename).addErrback(self.downloadFail)
        else:
            downloadPage(url, tempfilename).addCallback(self.downloadComplete, tempfilename).addErrback(self.downloadFail)

        os.close(tmpfd)

    def downloadFail(self, failure=None):
        print(("[EPG] download failed:", failure))

    def downloadComplete(self, data=None, filename=None):
        if debugs:
            print("*** downloadComplete ***")

        channellist_all = []
        with open(filename, "r+b") as f:
            try:
                channellist_all = json.load(f)
                self.xmltv_channel_list = []
                for channel in channellist_all:
                    self.xmltv_channel_list.append({"name": str(channel["name"]).strip("-"), "stream_id": str(channel["stream_id"]), "epg_channel_id": str(channel["epg_channel_id"]), "custom_sid": channel["custom_sid"]})
            except:
                pass

        os.remove(filename)
        self.buildXMLTV()

    def buildXMLTV(self):
        if debugs:
            print("*** buildXMLTV ***")

        safeName = re.sub(r'[\'\<\>\:\"\/\\\|\?\*\(\)\[\]]', "_", str(glob.active_playlist["playlist_info"]["name"]))
        safeName = re.sub(r" +", "_", safeName)
        safeName = re.sub(r"_+", "_", safeName)

        filepath = "/etc/epgimport/"

        if not os.path.exists(filepath):
            os.makedirs(filepath)

        epgfilename = "xstreamity." + str(safeName) + ".channels.xml"
        channelpath = os.path.join(filepath, epgfilename)

        # if xmltv file doesn't already exist, create file and build.
        if not os.path.isfile(channelpath):
            with open(channelpath, "a") as f:
                pass

        # buildXMLTVSourceFile
        sourcefile = "/etc/epgimport/xstreamity.sources.xml"
        if not os.path.isfile(sourcefile) or os.stat(sourcefile).st_size == 0:
            with open(sourcefile, "w") as f:
                xml_str = '<?xml version="1.0" encoding="utf-8"?>\n'
                xml_str += '<sources>\n'
                xml_str += '<sourcecat sourcecatname="XStreamity EPG">\n'
                xml_str += '</sourcecat>\n'
                xml_str += '</sources>\n'
                f.write(xml_str)

        try:
            import xml.etree.ElementTree as ET

            try:
                tree = ET.parse(sourcefile, parser=ET.XMLParser(encoding="utf-8"))
            except:
                return
            root = tree.getroot()
            sourcecat = root.find("sourcecat")

            exists = any(channelpath in sourceitem.attrib["channels"] for sourceitem in sourcecat)

            if not exists:
                source = ET.SubElement(sourcecat, "source", type="gen_xmltv", nocheck="1", channels=channelpath)
                description = ET.SubElement(source, "description")
                description.text = str(safeName)

                url = ET.SubElement(source, "url")
                url.text = str(glob.active_playlist["playlist_info"]["xmltv_api"])

                tree.write(sourcefile)
        except Exception as e:
            print(e)
            return

        try:
            with open(sourcefile, "r+") as f:
                xml_str = f.read()
                f.seek(0)
                doc = minidom.parseString(xml_str)
                xml_output = doc.toprettyxml(encoding="utf-8", indent="\t")
                try:
                    xml_output = os.linesep.join([s for s in xml_output.splitlines() if s.strip()])
                except:
                    xml_output = os.linesep.join([s for s in xml_output.decode().splitlines() if s.strip()])
                f.write(xml_output)
        except Exception as e:
            print(e)
            return

        # buildXMLTVChannelFile
        with open(channelpath, "w") as f:
            xml_str = '<?xml version="1.0" encoding="utf-8"?>\n'
            xml_str += '<channels>\n'

            for i, channel in enumerate(self.xmltv_channel_list):
                channelid = str(channel.get("epg_channel_id", ""))
                if channelid and "&" in channelid:
                    channelid = channelid.replace("&", "&amp;")

                stream_id = int(channel.get("stream_id", 0))
                try:
                    bouquet_id1 = int(stream_id) // 65535
                    bouquet_id2 = int(stream_id) - int(bouquet_id1 * 65535)
                except:
                    continue

                service_ref = "1:0:1:" + str(format(bouquet_id1, "x")) + ":" + str(format(bouquet_id2, "x")) + ":" + str(format(self.unique_ref, "x")) + ":0:0:0:0:http%3a//example.m3u8"

                custom_sid = normalize_custom_sid(channel.get("custom_sid"))
                if custom_sid:
                    service_ref = custom_sid + ":0:0:0:http%3a//example.m3u8"

                self.xmltv_channel_list[i]["serviceref"] = str(service_ref)
                name = self.xmltv_channel_list[i]["name"]

                if channelid and channelid != "None":
                    xml_str += '\t<channel id="' + str(channelid) + '">' + str(service_ref) + '</channel><!-- ' + str(name) + ' -->\n'

            xml_str += '</channels>\n'
            f.write(xml_str)

    def epgminus(self):
        if debugs:
            print("*** epgminus ***")

        self.epgtimeshift -= 1
        if self.epgtimeshift <= 0:
            self.epgtimeshift = 0
        self.addEPG()

    def epgplus(self):
        if debugs:
            print("*** epgplus ***")

        self.epgtimeshift += 1
        self.addEPG()

    def epgreset(self):
        if debugs:
            print("*** epgreset ***")

        self.epgtimeshift = 0
        self.addEPG()

    def showChoiceBoxDialog(self, Answer=None):
        if debugs:
            print("*** showChoiceBoxDialog ***")

        self["channel_actions"].setEnabled(False)
        self["category_actions"].setEnabled(False)
        glob.ChoiceBoxDialog['dialogactions'].execBegin()
        glob.ChoiceBoxDialog.show()
        self["menu_actions"].setEnabled(True)

    def closeChoiceBoxDialog(self, Answer=None):
        if debugs:
            print("*** closeChoiceBoxDialog ***")

        if glob.ChoiceBoxDialog:
            if self.level == 1:
                self["category_actions"].setEnabled(True)
                self["channel_actions"].setEnabled(False)

            if self.level == 2:
                self["category_actions"].setEnabled(False)
                self["channel_actions"].setEnabled(True)

            self["menu_actions"].setEnabled(False)
            glob.ChoiceBoxDialog.hide()
            glob.ChoiceBoxDialog['dialogactions'].execEnd()
            self.session.deleteDialog(glob.ChoiceBoxDialog)

    def showPopupMenu(self):
        if debugs:
            print("*** showPopupMenu ***")
        from . import channelmenu
        glob.current_list = self.prelist + self.list1 if self.level == 1 else self.list2
        glob.current_level = self.level
        if self.level == 1 or (self.level == 2 and self.chosen_category != "favourites" and self.chosen_category != "recents"):
            glob.current_screen = "live"
        else:
            glob.current_list = ""

        glob.ChoiceBoxDialog = self.session.instantiateDialog(channelmenu.XStreamity_ChannelMenu, "live")
        self.showChoiceBoxDialog()


def buildEPGListEntry(index, title, epgNowTime, epgNowTitle, epgNowDesc, epgNextTime, epgNextTitle, epgNextDesc, hidden, epgNowUnixTime, epgNextUnixTime):
    return (title, index, epgNowTime, epgNowTitle, epgNowDesc, epgNextTime, epgNextTitle, epgNextDesc, hidden, epgNowUnixTime, epgNextUnixTime)


def buildShortEPGListEntry(date_all, time_all, title, description, index, start_datetime, end_datetime, start_timestamp, stop_timestamp):
    return (title, date_all, time_all, description, index, start_datetime, end_datetime, start_timestamp, stop_timestamp)


def buildCategoryList(index, title, category_id, hidden, px_more=None):
    return (title, px_more, index, category_id, hidden)


def buildLiveStreamList(index, name, stream_id, stream_icon, next_url, favourite, watching, hidden, service_ref, px_play=None, px_fav=None, px_watching=None):
    png = px_play

    if favourite:
        png = px_fav

    if watching:
        png = px_watching

    return (name, png, index, next_url, stream_id, stream_icon, hidden, service_ref)
