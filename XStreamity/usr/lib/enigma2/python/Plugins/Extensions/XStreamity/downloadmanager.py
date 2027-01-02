#!/usr/bin/python
# -*- coding: utf-8 -*-

# https://mkvtoolnix.download/samples/
# https://github.com/OpenSPA/TVWeb/blob/master/usr/lib/enigma2/python/Plugins/Extensions/TVweb/plugin.py
# https://github.com/openatv/enigma2/blob/7.0/lib/python/Components/Task.py
# https://github.com/openatv/enigma2/blob/7.0/lib/python/Screens/TaskView.py
# https://forums.openpli.org/topic/52171-cancel-a-single-job-in-jobmanager-taskpy/

# Standard library imports
from __future__ import division
from .plugin import debugs
import json
import math
import os
import re
import time

try:
    from urlparse import urlparse
except:
    from urllib.parse import urlparse

try:
    from http.client import HTTPConnection
    HTTPConnection.debuglevel = 0
except:
    from httplib import HTTPConnection
    HTTPConnection.debuglevel = 0


# Third-party imports
import requests
from requests.adapters import HTTPAdapter, Retry


# Enigma2 components
from Components.ActionMap import ActionMap
from Components.Sources.List import List
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen
from Screens.ChoiceBox import ChoiceBox
from enigma import eServiceReference


# Local application/library-specific imports
from . import _
from .plugin import skin_directory, downloads_json, cfg
from .xStaticText import StaticText
from .Task import job_manager as JobManager
from .Task import Task, Job

hdr = {
    'User-Agent': str(cfg.useragent.value),
}

ui = False

temp1 = _("Not Started")
temp2 = _("In progress")
temp3 = _("Waiting")
temp4 = _("Error")
temp5 = _("Downloaded")
temp6 = _("File Deleted")


def convert_size(size_bytes):
    if size_bytes == 0:
        return "0B"
    size_name = ("B", "KB", "MB", "GB", "TB")
    i = int(math.floor(math.log(size_bytes, 1024)))
    p = math.pow(1024, i)
    s = round(size_bytes / p, 2)
    return "%s %s" % (s, size_name[i])


def detect_video_extension(file_path):
    # First try mimetypes if available
    try:
        import mimetypes
        # Get MIME type based on file content
        mime_type = mimetypes.guess_type(file_path)[0]

        if mime_type:
            # Map MIME types to our 4 allowed extensions
            mime_to_extension = {
                'video/mp4': '.mp4',
                'video/x-matroska': '.mkv',
                'video/avi': '.avi',
                'video/msvideo': '.avi',
                'video/x-msvideo': '.avi',
                'video/mpeg': '.ts',  # MPEG often uses .ts
                'video/MP2T': '.ts',
            }

            extension = mime_to_extension.get(mime_type)
            if extension:
                return extension
    except Exception as e:
        print("Error detecting file type with mimetypes: " + str(e))

    # Fallback to file signature detection
    try:
        with open(file_path, 'rb') as f:
            header = f.read(20)

        # File signatures for our 4 formats
        signatures = {
            b'\x00\x00\x00\x18ftypmp4': '.mp4',  # MP4
            b'\x1A\x45\xDF\xA3': '.mkv',         # Matroska/MKV
            b'RIFF': '.avi',                     # AVI
            b'\x00\x00\x01\xBA': '.ts',          # MPEG-TS
            b'\x00\x00\x01\xB3': '.ts',          # MPEG
        }

        for signature, extension in signatures.items():
            if header.startswith(signature):
                return extension

    except Exception as e:
        print("Error reading file signature: " + str(e))

    # Default to .mp4 if detection fails
    return '.mp4'


class downloadJob(Job):
    def __init__(self, toolbox, cmdline, filename, filmtitle, cover_url=""):
        Job.__init__(self, filmtitle)
        self.cmdline = cmdline
        self.filename = filename
        self.toolbox = toolbox
        self.retrycount = 0
        downloadTask(self, cmdline, filename, filmtitle, cover_url)

    def retry(self):
        assert self.status == self.FAILED
        self.restart()

    def cancel(self):
        self.abort()


# downloadtask code borrowed from old video plugins
class downloadTask(Task):
    def __init__(self, job, cmdline, filename, filmtitle, cover_url=""):
        Task.__init__(self, job, filmtitle)
        self.toolbox = job.toolbox
        self.setCmdline(cmdline)
        self.filename = filename
        self.filmtitle = filmtitle
        self.cover_url = cover_url
        self.error = None
        self.lasterrormsg = None
        self.progress = 0
        self.lastprogress = 0
        self.firstrun = True
        self.last_ui_update = time.time()
        self.last_ui_progress = None
        self.progress_tail = ""
        self.last_speed_sample_time = self.last_ui_update
        self.last_speed_sample_bytes = 0
        self.download_speed = 0

    def prepare(self):
        # Start sampling when wget actually starts, not when the job is queued.
        self.progress = 0
        self.lastprogress = 0
        self.firstrun = True
        self.last_ui_progress = None
        self.progress_tail = ""
        self.last_ui_update = time.time()
        self.last_speed_sample_time = self.last_ui_update
        try:
            self.last_speed_sample_bytes = os.path.getsize(self.filename)
        except OSError:
            self.last_speed_sample_bytes = 0
        self.download_speed = 0
        if ui:
            try:
                self.setDownloadSpeedText(_("Speed:") + " --")
                self.toolbox.updatescreen()
            except Exception as e:
                # A screen update must not prevent the queued download starting.
                print("Error updating download screen: " + str(e))

    def updateDownloadSpeed(self):
        now = time.time()
        elapsed = now - self.last_speed_sample_time
        if elapsed < 1:
            return

        try:
            current_bytes = os.path.getsize(self.filename)
        except OSError:
            current_bytes = self.last_speed_sample_bytes

        bytes_per_second = max(0, current_bytes - self.last_speed_sample_bytes) / elapsed
        self.download_speed = bytes_per_second
        self.last_speed_sample_bytes = current_bytes
        self.last_speed_sample_time = now

        if ui:
            if bytes_per_second >= 1024 * 1024:
                speed_text = "%.2f MB/s" % (bytes_per_second / (1024 * 1024))
            elif bytes_per_second >= 1024:
                speed_text = "%.1f KB/s" % (bytes_per_second / 1024)
            else:
                speed_text = "%.0f B/s" % bytes_per_second
            self.setDownloadSpeedText(_("Speed:") + " " + speed_text)

    def setDownloadSpeedText(self, text):
        try:
            self.toolbox["download_speed"].setText(text)
        except KeyError:
            # Older/HD/UHD skins may not define the optional speed label.
            pass

    def processOutput(self, data):
        try:
            self.updateDownloadSpeed()
            if isinstance(data, bytes):
                data = data.decode("utf-8", "replace")
            elif not isinstance(data, str):
                data = str(data)

            # Only retain digits that could be part of an unfinished percentage.
            # Always prepend them, even if the new chunk already contains a %.
            progress_data = self.progress_tail + data
            matches = re.findall(r'([0-9]+)%', progress_data)
            tail = re.search(r'[0-9]+\Z', progress_data)
            self.progress_tail = tail.group(0)[-32:] if tail else ""
            if not matches:
                return

            # Keep the original behaviour when wget restarts at a lower value.
            progress = max(0, min(int(matches[-1]), 100))
            self.progress = progress
            self.lastprogress = progress
            now = time.time()

            # Display the first and final percentage immediately. Otherwise
            # redraw at most every two seconds, even if progress changes slowly.
            changed = progress != self.last_ui_progress
            if ui and (self.firstrun or (changed and (now - self.last_ui_update >= 2 or progress == 100))):
                self.toolbox.updatescreen()
                self.last_ui_update = now
                self.last_ui_progress = progress
            self.firstrun = False
        except Exception as errormsg:
            # Never feed download progress chunks into Task.output_line: wget
            # can emit an unbounded stream without newline delimiters.
            print("Error processing download progress: " + str(errormsg))

    def processOutputLine(self, line):
        pass

    def afterRun(self):
        if self.getProgress() == 100 or self.progress == 100:
            try:
                self.toolbox.download_finished(self.filename, self.filmtitle, self.cover_url)
            except Exception as e:
                print(e)
        if ui:
            self.setDownloadSpeedText(_("Speed:") + " --")


class XStreamity_DownloadManager(Screen):

    def __init__(self, session):
        if debugs:
            print("*** init  ***")
        global ui
        ui = True
        Screen.__init__(self, session)

        self.session = session

        self.setup_title = _("VOD Download Manager")

        self.drawList = []
        self.downloads_all = []

        if cfg.interface.value == "xstreamity":
            skin_path = os.path.join(skin_directory, cfg.interface.value, cfg.xstreamity_skin.value)

        if cfg.interface.value == "xklass":
            skin_path = os.path.join(skin_directory, cfg.interface.value, cfg.xklass_skin.value)

        skin = os.path.join(skin_path, "downloadmanager.xml")

        with open(skin, "r") as f:
            self.skin = f.read()

        self["downloadlist"] = List(self.drawList, enableWrapAround=True)
        self["downloadlist"].onSelectionChanged.append(self.selectionChanged)

        self["key_red"] = StaticText(_("Back"))
        self["key_green"] = StaticText()
        self["key_yellow"] = StaticText()

        self["diskspace"] = StaticText()
        self["download_speed"] = StaticText(_("Speed:") + " --")

        self["xstreamity_actions"] = ActionMap(["XStreamityActions"], {
            "red": self.keyCancel,
            "cancel": self.keyCancel,
            "green": self.download,
            "ok": self.download,
            "yellow": self.delete,
        }, -2)

        self.onFirstExecBegin.append(self.start)
        self.onLayoutFinish.append(self.__layoutFinished)

    def __layoutFinished(self):
        self.setTitle(self.setup_title)

    def cleantitle(self, title):
        if debugs:
            print("*** cleantitle ***")
        cleanName = re.sub(r'[\'\<\>\:\"\/\\\|\?\*\(\)\[\]]', "", str(title))
        cleanName = re.sub(r'\s+', ' ', cleanName)  # Replace multiple spaces with a single space
        cleanName = cleanName.strip()  # Remove leading and trailing spaces
        cleanName = cleanName.replace(' ', '-')  # Replace spaces with hyphens
        cleanName = re.sub(r'[-]+', '-', cleanName)  # Replace multiple hyphens with a single hyphen
        return cleanName

    def start(self):
        if debugs:
            print("*** start ***")
        self.readJsonFile()
        self.cleanalltitles()
        self.diskspace()
        self.getDownloadSize()
        self.checkactivedownloads()
        self.reattachDownloads()

    def readJsonFile(self):
        if debugs:
            print("*** readJsonFile ***")

        del self.downloads_all[:]

        if os.path.isfile(downloads_json):
            try:
                with open(downloads_json, "r") as f:
                    data = json.load(f)

                if isinstance(data, list):
                    self.downloads_all.extend(data)
            except Exception as e:
                print("Error reading JSON file:", e)
                with open(downloads_json, "w") as f:
                    json.dump(self.downloads_all, f, indent=4)
        else:
            print("Downloads JSON file does not exist. Creating...")
            with open(downloads_json, "w") as f:
                json.dump(self.downloads_all, f, indent=4)

        self.sortlist()

    def diskspace(self):
        if debugs:
            print("*** diskspace ***")
        try:
            stat = os.statvfs(cfg.downloadlocation.value)
            free = convert_size(float(stat.f_bfree * stat.f_bsize))
            total = convert_size(float(stat.f_blocks * stat.f_bsize))
        except Exception as e:
            print(e)
            free = "-?-"
            total = "-?-"
        self["diskspace"].setText(_("Free Space:") + " " + str(free) + " " + _("of") + " " + str(total))

    def cleanalltitles(self):
        if debugs:
            print("*** cleanalltitles ***")
        for video in self.downloads_all:
            video[1] = self.cleantitle(video[1])

    def getDownloadSize(self):
        if debugs:
            print("*** getDownloadSize ***")
        x = 0
        for video in self.downloads_all:

            if video[5] == 0:
                url = video[2]

                retries = Retry(total=1, backoff_factor=1)
                adapter = HTTPAdapter(max_retries=retries)

                with requests.Session() as http:
                    http.mount("http://", adapter)
                    http.mount("https://", adapter)

                    try:
                        r = http.get(url, headers=hdr, timeout=20, verify=False, stream=True)
                        r.raise_for_status()

                        if r.status_code == requests.codes.ok or r.status_code == 206:
                            content_length = r.headers.get("content-length")

                            if content_length:
                                content_length = float(content_length)
                            else:
                                content_range = r.headers.get("Content-Range")
                                if content_range:
                                    try:
                                        range_info = content_range.split(" ")[1].split("/")
                                        content_length = float(range_info[1])
                                    except Exception:
                                        content_length = 0
                                else:
                                    content_length = 0

                            video[5] = content_length

                            if content_length:
                                if video[3] == "Error":
                                    video[3] = "Not Started"
                            else:
                                video[3] = "Error"

                        else:
                            video[3] = "Error"

                    except Exception as e:
                        print(e)
                        video[5] = 0
                        video[3] = "Error"

            x += 1
            if x == 5:
                x = 0
                time.sleep(1)

        self.saveJson()

    def checkactivedownloads(self):
        if debugs:
            print("***  checkactivedownloads ***")
        standard_extensions = ['.mp4', '.mkv', '.avi', '.ts']
        for video in self.downloads_all:
            filmtitle = str(video[1])

            try:
                extension = str(os.path.splitext(video[2])[-1])
            except Exception as e:
                print(e)
                extension = ""

            # Check for file with original extension first
            original_filename = str(filmtitle) + str(extension)
            original_path = os.path.join(cfg.downloadlocation.value, original_filename)

            # If file doesn't exist with original extension, check with our 4 standard extensions
            if not os.path.exists(original_path):
                for ext in standard_extensions:
                    alt_filename = str(filmtitle) + ext
                    alt_path = os.path.join(cfg.downloadlocation.value, alt_filename)
                    if os.path.exists(alt_path):
                        original_path = alt_path
                        break

            path = original_path
            totalbytes = video[5]

            if os.path.exists(path):
                recbytes = os.path.getsize(path)
                if int(totalbytes) != int(recbytes):
                    try:
                        video[4] = int((float(recbytes) / float(totalbytes)) * 100) - 2
                    except Exception as e:
                        print(e)
                        video[4] = 0

                    if video[4] < 0:
                        video[4] = 0

                    # A partially restored file can be resumed manually.
                    if video[3] == "File Deleted":
                        video[3] = "Not Started"
                else:
                    video[3] = "Downloaded"

                if video[3] == "Downloaded":
                    video[4] = 100
            elif video[3] in ("Downloaded", "File Deleted"):
                video[3] = "File Deleted"
                video[4] = 0
            elif video[3] in ("In progress", "Waiting"):
                video[4] = 0

        self.buildList()
        self.saveJson()

    def getDownloadJobs(self):
        # Task.py's getPendingJobs() omits the waiting jobs while an active
        # job exists. Read both parts of the actual FIFO queue without changing it.
        jobs = []
        if JobManager.active_job is not None:
            jobs.append(JobManager.active_job)
        jobs.extend(JobManager.active_jobs)
        return [job for job in jobs if isinstance(job, downloadJob)]

    def reattachDownloads(self):
        if debugs:
            print("*** reattachDownloads ***")

        jobs = self.getDownloadJobs()
        pending_titles = set(str(job.name) for job in jobs)
        for job in jobs:
            # Rebind active AND waiting jobs to the newly opened screen.
            # Do not cancel, remove, restart or enqueue anything on re-entry.
            job.toolbox = self
            job.onFail = self.fail
            for task in job.tasks:
                if isinstance(task, downloadTask):
                    task.toolbox = self
                    if job.status == job.IN_PROGRESS:
                        task.last_ui_update = time.time()

        # After a receiver/plugin restart, stale JSON states are not real jobs.
        # Make them manually resumable with wget -c instead of auto-starting.
        for video in self.downloads_all:
            if video[3] in ("In progress", "Waiting") and str(video[1]) not in pending_titles:
                video[3] = "Not Started"

        self.updatescreen()
        self.sortlist()
        self.buildList()
        self.saveJson()

    def fail(self, job=None, task=None, problems=None):
        if debugs:
            print("*** fail ***")
        return False

    def buildList(self):
        if debugs:
            print("*** buildList ***")

        del self.drawList[:]

        for x in self.downloads_all:
            self.drawList.append(
                self.buildListEntry(
                    x[0], x[1], x[2], str(x[3]), x[4], x[5],
                    x[6] if len(x) > 6 else "",
                    x[7] if len(x) > 7 else "",
                    x[8] if len(x) > 8 else "",
                    x[9] if len(x) > 9 else ""
                )
            )

        self["downloadlist"].setList(self.drawList)

    def updatescreen(self):
        if debugs:
            print("*** updatescreen ***")
        self.diskspace()
        self.getprogress()

    def sortlist(self):
        if debugs:
            print("*** sortlist ***")
        order = {"In progress": 0, "Waiting": 1, "Not Started": 2, "Error": 3, "Downloaded": 4, "File Deleted": 5}
        self.downloads_all.sort(key=lambda x: order[x[3]])

    def getprogress(self):
        if debugs:
            print("*** getprogress ***")
        jobs = self.getDownloadJobs()
        state_changed = False
        list_changed = False
        for job in jobs:
            jobname = str(job.name)
            for video in self.downloads_all:
                if str(video[1]) == jobname:
                    state = video[3]
                    if job.status == job.NOT_STARTED:
                        state = "Waiting"
                    elif job.status == job.IN_PROGRESS:
                        state = "In progress"
                    if state != video[3]:
                        video[3] = state
                        state_changed = True
                        list_changed = True

                    # Keep the original wget/job percentage for live downloads.
                    progress = job.progress
                    if video[4] != progress:
                        video[4] = progress
                        list_changed = True
                    break

        if list_changed:
            self.buildList()
        if state_changed:
            self.saveJson()

    def saveJson(self):
        if debugs:
            print("*** savejson ***")
        with open(downloads_json, "w") as f:
            json.dump(self.downloads_all, f, indent=4)

    def selectionChanged(self):
        if debugs:
            print("*** selectionchanged ***")
        if self["downloadlist"].getCurrent():
            if self["downloadlist"].getCurrent()[3] == _("In progress") or self["downloadlist"].getCurrent()[3] == _("Waiting"):
                self["key_green"].setText(_("Cancel"))
                self["key_yellow"].setText("")
            elif self["downloadlist"].getCurrent()[3] in (_("Not Started"), _("File Deleted")):
                self["key_green"].setText(_("Download"))
                self["key_yellow"].setText(_("Remove"))
            elif self["downloadlist"].getCurrent()[3] == _("Error") or self["downloadlist"].getCurrent()[3] == _("Downloaded"):
                self["key_green"].setText("")
                self["key_yellow"].setText(_("Remove"))
        else:
            self["key_green"].setText("")
            self["key_yellow"].setText("")

    def keyCancel(self, answer=None):
        global ui
        ui = False
        self.saveJson()
        self.close()

    def download(self):
        if debugs:
            print("*** download ***")
        if not os.path.exists(cfg.downloadlocation.value) or cfg.downloadlocation.value is None:
            self.session.open(MessageBox, _("Vod Download folder location does not exist.\n\n" + str(cfg.downloadlocation.value) + _("Please set download folder in Main Settings.")), type=MessageBox.TYPE_WARNING)
            return

        if self["downloadlist"].getCurrent():

            self.dtype = self["downloadlist"].getCurrent()[0]
            self.filmtitle = self["downloadlist"].getCurrent()[1]

            current = self["downloadlist"].getCurrent()

            if current and len(current) > 7:
                self.filmdescription = current[7]
            else:
                self.filmdescription = ""

            if current and len(current) > 8:
                self.filmduration = current[8]
            else:
                self.filmduration = ""

            if current and len(current) > 9:
                self.filmchannel = current[9]
            else:
                self.filmchannel = ""

            if current and len(current) > 10:
                self.filmdate = current[10]
            else:
                self.filmdate = ""

            self.url = self["downloadlist"].getCurrent()[2]

            try:
                self.extension = str(os.path.splitext(self.url)[-1])
            except:
                self.extension = ""

            filename = str(self.filmtitle) + str(self.extension)
            self.shortpath = str(cfg.downloadlocation.getValue())
            self.path = os.path.join(cfg.downloadlocation.getValue(), filename)

            parsed_uri = urlparse(self.url)
            video_domain = parsed_uri.hostname

            if self["downloadlist"].getCurrent()[3] in (_("Not Started"), _("File Deleted")):

                if self.session.nav.getCurrentlyPlayingServiceReference():
                    playingstream = self.session.nav.getCurrentlyPlayingServiceReference().toString()

                    if str(video_domain) in playingstream:
                        # stop iptv
                        if self.session.nav.getCurrentlyPlayingServiceReference():
                            self.session.nav.stopService()

                cmd = "wget -U 'Enigma2 - XStreamity Plugin' -c '%s' -O '%s%s'" % (self.url, self.shortpath, filename)

                if "https" in str(self.url):
                    cmd = "wget --no-check-certificate -U 'Enigma2 - XStreamity Plugin' -c '%s' -O '%s%s'" % (self.url, self.shortpath, filename)

                try:
                    selected_index = self["downloadlist"].getIndex()
                    cover_url = self.downloads_all[selected_index][10] if len(self.downloads_all[selected_index]) > 10 else ""
                    JobManager.AddJob(downloadJob(self, cmd, self.path, self.filmtitle, cover_url), onFail=self.fail)
                except Exception as e:
                    print(e)

                try:
                    self.updatescreen()
                    self.sortlist()
                    self.buildList()
                    self["downloadlist"].setIndex(0)
                    self.saveJson()
                except Exception as e:
                    print(e)

            elif self["downloadlist"].getCurrent()[3] == _("In progress") or self["downloadlist"].getCurrent()[3] == _("Waiting"):
                self.cancelConfirm()

    def cancelConfirm(self, answer=None):
        if debugs:
            print("*** cancelconfirm ***")
        if answer is None:
            self.session.openWithCallback(self.cancelConfirm, MessageBox, _("Cancel this download?"))
        elif answer:
            self.cancelJob()
        else:
            return

    def cancelJob(self, answer=None):
        if debugs:
            print("*** canceljobs ***")

        for video in self.downloads_all:
            if str(video[1]) == str(self.filmtitle):
                video[3] = "Not Started"
                self.buildList()
                self.saveJson()

        jobs = self.getDownloadJobs()

        for job in jobs:
            jobname = str(job.name)
            if self.filmtitle == jobname:

                if job.status == job.NOT_STARTED:
                    JobManager.active_jobs.remove(job)

                elif job.status == job.IN_PROGRESS:
                    job.cancel()
                break

        self.updatescreen()

    def delete(self):
        if debugs:
            print("*** delete ***")
        if self["downloadlist"].getCurrent():
            currentindex = self["downloadlist"].getIndex()
            if self.downloads_all[currentindex][3] in ["In progress", "Waiting"]:
                return
            else:
                # Show a ChoiceBox with multiple options
                self.session.openWithCallback(
                    self.delete_callback,
                    ChoiceBox,
                    title=_("Select an action:"),
                    list=[
                        (_("Delete this entry"), "delete_entry"),
                        (_("Delete all downloaded entries"), "delete_all"),
                        (_("Cancel"), "cancel")
                    ]
                )

    def delete_callback(self, answer=None):
        if debugs:
            print("*** delete_callback ***", answer)
        if answer is not None:
            if answer[1] == "delete_entry":
                self.delete_entry()
            elif answer[1] == "delete_all":
                self.delete_all()
            elif answer[1] == "cancel":
                return

    def delete_entry(self):
        if debugs:
            print("*** delete_entry ***")
        currentindex = self["downloadlist"].getIndex()
        del self.downloads_all[currentindex]

        self.sortlist()
        self.buildList()
        self.saveJson()

    def delete_all(self):
        if debugs:
            print("*** delete_all ***")
        self.downloads_all[:] = [
            entry for entry in self.downloads_all if entry[3] not in ("Downloaded", "File Deleted")
        ]

        self.sortlist()
        self.buildList()
        self.saveJson()

    def createMetaFile(self, filename, dtype, filmtitle, filmdescription, filmduration, filmchannel, filmdate):
        if debugs:
            print("*** createmetafile ***", filename, filmtitle, filmdescription, filmduration, filmchannel, filmdate)

        try:
            serviceref = eServiceReference(4097, 0, filename)
            meta_path = "%s.meta" % filename

            recording_time = int(time.time())

            if filmdate:
                recording_time = filmdate

            tags = dtype

            try:
                duration_minutes = float(filmduration)
                length_in_pts = int(duration_minutes * 60 * 90000)
            except Exception as e:
                print(e)
                length_in_pts = 0

            filesize = 0
            if os.path.exists(filename):
                filesize = os.path.getsize(filename)

            filmdescription = ", ".join(line.strip() for line in filmdescription.splitlines() if line.strip())

            with open(meta_path, "w") as f:
                f.write("%s:%s\n" % (serviceref.toString(), filmchannel))
                f.write("%s\n" % filmtitle)
                f.write("%s\n" % filmdescription)
                f.write("%s\n" % recording_time)
                f.write("%s\n" % tags)
                f.write("%i\n" % length_in_pts)
                f.write("%i\n" % filesize)

        except Exception as e:
            print(e)

        return

    def download_finished(self, filename, filmtitle, cover_url=""):
        if debugs:
            print("*** downloaded_finished ***")

        standard_extensions = ['.mp4', '.mkv', '.avi', '.ts']

        # Check if the current file extension is not standard
        file_name, current_extension = os.path.splitext(filename)
        current_extension = current_extension.lower()

        if current_extension not in standard_extensions and os.path.exists(filename):
            detected_extension = detect_video_extension(filename)

            new_filename = file_name + detected_extension
            try:
                os.rename(filename, new_filename)
                filename = new_filename
            except Exception as e:
                print("Error renaming file: " + str(e))

        if os.path.isfile(downloads_json):
            try:
                with open(downloads_json, "r") as f:
                    data = json.load(f)

                if isinstance(data, list):
                    del self.downloads_all[:]
                    self.downloads_all.extend(data)
            except Exception as e:
                print(e)

        video_index = None
        dtype = ""
        filmtitle = str(filmtitle)
        filmdescription = ""
        filmduration = ""
        filmchannel = ""
        filmdate = ""

        for index, video in enumerate(self.downloads_all):
            if len(video) > 1 and str(video[1]) == str(filmtitle):
                video_index = index

                if len(video) > 0:
                    dtype = video[0]

                if len(video) > 6:
                    filmdescription = video[6]

                if len(video) > 7:
                    filmduration = video[7]

                if len(video) > 8:
                    filmchannel = video[8]

                if len(video) > 9:
                    filmdate = video[9]

                break

        if video_index is None:
            print("Finished download not found in downloads list: " + str(filmtitle))
            return

        self.downloads_all[video_index][3] = "Downloaded"
        self.downloads_all[video_index][4] = 100

        if ui:
            self.sortlist()
            self.buildList()

        self.createMetaFile(
            filename,
            dtype,
            filmtitle,
            filmdescription,
            filmduration,
            filmchannel,
            filmdate
        )

        if cover_url:
            self.saveCoverImage(cover_url, os.path.splitext(filename)[0] + ".jpg")

        self.saveJson()

    def saveCoverImage(self, cover_url, cover_path):
        if not cover_url or os.path.exists(cover_path):
            return

        temp_path = cover_path + ".tmp"
        response = None
        try:
            response = requests.get(cover_url, headers=hdr, timeout=20, verify=False, stream=True)
            response.raise_for_status()

            image_written = False
            with open(temp_path, "wb") as cover_file:
                for chunk in response.iter_content(chunk_size=65536):
                    if chunk:
                        cover_file.write(chunk)
                        image_written = True

            if image_written:
                if os.path.exists(cover_path):
                    os.remove(cover_path)
                os.rename(temp_path, cover_path)
            elif os.path.exists(temp_path):
                os.remove(temp_path)
        except Exception as e:
            print("Error saving VOD cover image: " + str(e))
            try:
                if os.path.exists(temp_path):
                    os.remove(temp_path)
            except Exception:
                pass
        finally:
            if response is not None:
                try:
                    response.close()
                except Exception:
                    pass

    def buildListEntry(self, dtype, title, url, state, progress, length, description, duration, channel, date):
        progresspercent = str(progress) + "%"
        length = convert_size(length)
        return (str(dtype), str(title), str(url), _(state), int(progress), str(progresspercent), str(length), str(description), str(duration), str(channel), str(date))
