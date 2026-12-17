import os
import sys
import json
import time
import shutil
import subprocess
import threading
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any, Tuple
from PySide6.QtCore import QObject, Signal, QThread

from . import audio_timestamps
from .app_paths import file_fingerprint, find_binary
from .logger import get_logger

logger = get_logger("FFmpegEncoder")

# Windows flag to prevent flashing console windows when running background subprocesses
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

# Cache detected hardware encoders so we only probe once per session
_DETECTED_ENCODERS: Optional[Dict[str, bool]] = None
_ENCODER_LOCK = threading.Lock()
_VERSION_CACHE: Dict[Any, Tuple[bool, str, str]] = {}   # ffmpeg exe fingerprint -> its status


def get_ffmpeg_path() -> Optional[str]:
    """Resolves the standalone ffmpeg binary: the app home's bin folder (plus the repo's bin in a
    source checkout, and the install folder's bundled copy for now). See app_paths.find_binary."""
    binary_name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    return find_binary(binary_name)


def get_ffmpeg_status() -> Tuple[bool, str, str]:
    """Returns (is_available, version_label, binary_path)."""
    path = get_ffmpeg_path()
    if not path:
        return False, "Not Found", ""

    key = file_fingerprint(path)       # the same exe answers the same way: start it once, not on every label
    if key is not None and key in _VERSION_CACHE:
        return _VERSION_CACHE[key]
    try:
        proc = subprocess.run(
            [path, "-version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=3.0,
            creationflags=CREATE_NO_WINDOW
        )
        first_line = proc.stdout.splitlines()[0] if proc.stdout else "ffmpeg"
        version_part = first_line.split("Copyright")[0].strip()
        result = (True, version_part, path)
        if key is not None:
            _VERSION_CACHE[key] = result
        return result
    except Exception as e:
        return True, f"Detected ({os.path.basename(path)})", path    # not remembered: a slow first start may pass next time


def detect_available_encoders(force_refresh: bool = False) -> Dict[str, bool]:
    """
    Probes ffmpeg to identify compiled and operational hardware/software encoders.
    Returns a dict e.g. {'h264_nvenc': True, 'hevc_nvenc': True, 'h264_qsv': False, 'libx264': True}.
    Persists results to SQLite settings cache so subsequent app launches load in <0.5ms without running subprocesses.
    """
    global _DETECTED_ENCODERS
    with _ENCODER_LOCK:
        if _DETECTED_ENCODERS is not None and not force_refresh:
            return dict(_DETECTED_ENCODERS)

        if not force_refresh:
            try:
                from .database import db
                cached_raw = db.get_setting("hw_encoders_cache")
                if cached_raw:
                    cached_dict = json.loads(cached_raw)
                    if isinstance(cached_dict, dict) and cached_dict:
                        _DETECTED_ENCODERS = cached_dict
                        return dict(_DETECTED_ENCODERS)
            except Exception:
                pass

        path = get_ffmpeg_path()
        results = {
            "h264_nvenc": False,
            "hevc_nvenc": False,
            "h264_qsv": False,
            "hevc_qsv": False,
            "h264_amf": False,
            "hevc_amf": False,
            "libx264": False,
            "libx265": False,
        }

        if not path:
            _DETECTED_ENCODERS = results
            return results

        try:
            # 1. Check compiled encoders list
            proc = subprocess.run(
                [path, "-hide_banner", "-encoders"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=4.0,
                creationflags=CREATE_NO_WINDOW
            )
            out = proc.stdout.lower()
            for enc in results.keys():
                if f" {enc} " in out:
                    results[enc] = True

            # 2. Verify operational viability of hardware encoders with 0.1s dummy test
            # Note: NVIDIA NVENC requires >= 144x144 frame dimension; using 256x256 testsrc
            hw_tests = ["h264_nvenc", "hevc_nvenc", "h264_qsv", "hevc_qsv", "h264_amf", "hevc_amf"]
            for hw in hw_tests:
                if results.get(hw):
                    try:
                        test_p = subprocess.run(
                            [
                                path, "-hide_banner", "-v", "error",
                                "-f", "lavfi", "-i", "testsrc=duration=0.1:size=256x256:rate=24",
                                "-c:v", hw, "-f", "null", "-"
                            ],
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                            timeout=2.5,
                            creationflags=CREATE_NO_WINDOW
                        )
                        if test_p.returncode != 0:
                            results[hw] = False
                    except Exception:
                        results[hw] = False

        except Exception as e:
            logger.warning(f"Failed to probe encoders via FFmpeg: {e}")

        _DETECTED_ENCODERS = results
        try:
            from .database import db
            db.set_setting("hw_encoders_cache", json.dumps(results))
        except Exception:
            pass
        logger.info(f"Hardware encoder probe complete: {results}")
        return results


def cached_encoders() -> Optional[Dict[str, bool]]:
    """What the encoder probe already found (this session or a past one), or None. Never starts ffmpeg and never
    waits for the probe, so the screen can use it without freezing."""
    if _DETECTED_ENCODERS is not None:
        return dict(_DETECTED_ENCODERS)
    try:
        from .database import db
        raw = db.get_setting("hw_encoders_cache")
        data = json.loads(raw) if raw else None
        return data if isinstance(data, dict) and data else None
    except Exception:
        return None


def get_hardware_status_summary(wait: bool = True) -> Tuple[str, str]:
    """
    Returns (status_headline, best_encoder_name) for UI display.
    e.g. ("NVIDIA NVENC Ready", "h264_nvenc") or ("AMD AMF Ready", "h264_amf")
    wait=False (used while a window is being drawn): if the probe has not finished yet, say "Checking hardware..."
    right away instead of making the screen wait for ffmpeg.
    """
    if wait:
        encoders = detect_available_encoders()
    else:
        encoders = cached_encoders()
        if encoders is None:
            return "Checking hardware...", "libx264"
    if encoders.get("h264_nvenc") or encoders.get("hevc_nvenc"):
        return "NVIDIA NVENC Ready", "h264_nvenc"
    if encoders.get("h264_amf") or encoders.get("hevc_amf"):
        return "AMD AMF Ready", "h264_amf"
    if encoders.get("h264_qsv") or encoders.get("hevc_qsv"):
        return "Intel QuickSync Ready", "h264_qsv"
    return "CPU Software (No GPU Detected)", "libx264"


def get_encoder_catalog() -> List[Tuple[str, str, bool, str]]:
    """
    Returns full list of supported H.264 encoder definitions.
    Strictly forces H.264 (AVC) across all hardware/software engines for 100% universal NLE Premiere Pro compatibility.
    (encoder_id, display_label, is_supported_on_current_machine, requirement_note)
    """
    encoders = detect_available_encoders()
    return [
        ("h264_nvenc", "NVIDIA NVENC H.264 (Recommended)", bool(encoders.get("h264_nvenc")), "Requires NVIDIA GPU"),
        ("h264_qsv", "Intel QuickSync H.264", bool(encoders.get("h264_qsv")), "Requires Intel Arc / iGPU"),
        ("h264_amf", "AMD AMF H.264", bool(encoders.get("h264_amf")), "Requires AMD Radeon GPU"),
        ("libx264", "CPU Software H.264 (libx264)", True, "Universal CPU Fallback"),
    ]


def get_recommended_encoder(prefer_hevc: bool = False) -> str:
    """Returns the best available H.264 encoder for the local machine (strictly forcing H.264)."""
    encoders = detect_available_encoders()
    if encoders.get("h264_nvenc"):
        return "h264_nvenc"
    if encoders.get("h264_qsv"):
        return "h264_qsv"
    if encoders.get("h264_amf"):
        return "h264_amf"
    return "libx264"


def send_to_recycle_bin(file_path: str) -> bool:
    """
    Moves a file safely to the Windows Recycle Bin using native Win32 shell32.SHFileOperationW.
    Zero external dependencies, supports Windows Ctrl+Z undo.
    """
    if not os.path.exists(file_path):
        return True

    if os.name != "nt":
        try:
            os.remove(file_path)
            return True
        except Exception:
            return False

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", wintypes.WORD),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", wintypes.LPVOID),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    FO_DELETE = 0x0003
    FOF_ALLOWUNDO = 0x0040
    FOF_NOCONFIRMATION = 0x0010
    FOF_SILENT = 0x0004
    FOF_NOERRORUI = 0x0400

    try:
        # Win32 double-null terminated string requirement
        double_null_path = os.path.abspath(file_path) + "\0\0"
        file_op = SHFILEOPSTRUCTW()
        file_op.wFunc = FO_DELETE
        file_op.pFrom = double_null_path
        file_op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI

        result = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(file_op))
        success = (result == 0 and not file_op.fAnyOperationsAborted and not os.path.exists(file_path))
        if success:
            logger.info(f"File moved to Windows Recycle Bin: {file_path}")
        else:
            logger.warning(f"SHFileOperationW returned code {result} for {file_path}")
        return success
    except Exception as e:
        logger.error(f"Error moving file to Recycle Bin: {e}")
        return False


def is_file_locked(file_path: str) -> bool:
    """Tests if another application (like Premiere Pro or Media Player) has an exclusive lock on the file."""
    if not os.path.exists(file_path):
        return False
    try:
        # Attempt to open file for append without truncating
        with open(file_path, "r+b"):
            pass
        return False
    except (PermissionError, IOError):
        return True


@dataclass
class TranscodeConfig:
    target_fps: float = 0.0          # 0.0 = auto-snap to nearest standard CFR
    encoder: str = "auto"            # "auto", "h264_nvenc", "hevc_nvenc", "h264_qsv", "libx264"
    crf: int = 18                    # 14..28 (18 = Near-Lossless, 23 = Bodycam Space-Saver)
    preset: str = "p6"               # nvenc: p4..p7, x264: medium/slow
    max_height: Optional[int] = None # None = keep original, 1080 = downscale 4K to 1080p
    deinterlace: str = "auto"        # "auto" (bwdif if interlaced), "bwdif" (force), "yadif", "off"
    audio_mode: str = "copy"         # Copy, except files with uneven audio timestamps (rebuilt). "fix" = rebuild audio only, video untouched
    replace_original: bool = True    # Send original to Recycle Bin and swap
    custom_args: List[str] = field(default_factory=list)


@dataclass
class TranscodeProgress:
    frame: int = 0
    fps: float = 0.0
    size_kb: int = 0
    time_seconds: float = 0.0
    total_seconds: float = 0.0
    speed: float = 0.0
    percent: float = 0.0
    eta_seconds: float = 0.0


class TranscodeWorker(QThread):
    """Asynchronous background worker running FFmpeg with machine-readable progress parsing."""
    started = Signal(str)                                # source_path
    progress = Signal(float, str, object)                # (percent 0..100, status_text, TranscodeProgress)
    finished = Signal(bool, str, str)                    # (success, final_path_or_error, summary_msg)
    cancelled = Signal()

    def __init__(self, source_path: str, config: TranscodeConfig, output_path: Optional[str] = None, parent=None):
        super().__init__(parent)
        self.source_path = os.path.abspath(source_path)
        self.config = config
        self.output_path = os.path.abspath(output_path) if output_path else None
        self._proc: Optional[subprocess.Popen] = None
        self._cancelled = False
        self._temp_path: Optional[str] = None

    def run(self):
        ffmpeg_bin = get_ffmpeg_path()
        if not ffmpeg_bin:
            self.finished.emit(False, "FFmpeg executable not found", "Could not locate ffmpeg.exe.")
            return

        if not os.path.isfile(self.source_path):
            self.finished.emit(False, f"Source file does not exist: {self.source_path}", "Source file missing.")
            return

        # 1. Probe source duration and target FPS
        from .media_probe import probe_media_file
        probed = probe_media_file(self.source_path)
        total_duration = probed.duration_seconds if probed else 0.0
        source_fps = probed.frame_rate if probed else 24.0

        # Determine target CFR framerate
        target_fps = self.config.target_fps
        if target_fps <= 0.0:
            from .timecode_engine import analyze_framerate
            exact_fps, nom_fps, is_vfr, is_std = analyze_framerate(source_fps, probed.avg_frame_rate if probed else 0.0)
            target_fps = exact_fps

        # Resolve encoder (strictly force H.264 for universal NLE Premiere Pro compatibility)
        encoder = self.config.encoder
        if not encoder or encoder == "auto":
            encoder = get_recommended_encoder()

        # Remap any legacy or accidental HEVC requests to H.264 equivalents
        hevc_to_h264 = {
            "hevc_nvenc": "h264_nvenc",
            "hevc_qsv": "h264_qsv",
            "hevc_amf": "h264_amf",
            "libx265": "libx264",
        }
        if encoder in hevc_to_h264:
            logger.info(f"Forcing H.264: remapped '{encoder}' to '{hevc_to_h264[encoder]}'")
            encoder = hevc_to_h264[encoder]

        # Verify that the selected H.264 encoder is actually operational, fallback to libx264 if not
        encoders = detect_available_encoders()
        if not encoders.get(encoder, False):
            logger.warning(f"Selected encoder '{encoder}' is not available on this machine. Falling back to universal libx264.")
            encoder = "libx264"

        # Generate temporary output sibling file
        src_dir = os.path.dirname(self.source_path)
        src_name, _ = os.path.splitext(os.path.basename(self.source_path))
        self._temp_path = os.path.join(src_dir, f"{src_name}.click_transcode.mp4")

        # Build FFmpeg CLI command
        cmd = [
            ffmpeg_bin, "-y", "-v", "error",
            "-progress", "pipe:1",
            "-i", self.source_path,
            "-fps_mode", "cfr",
            "-r", f"{target_fps:.3f}".rstrip("0").rstrip("."),
        ]

        # Video Codec & Quality Options (Strictly H.264)
        if encoder == "h264_nvenc":
            cmd.extend([
                "-c:v", "h264_nvenc",
                "-preset", self.config.preset or "p6",
                "-cq", str(self.config.crf),
                "-b:v", "0",
            ])
        elif encoder == "h264_amf":
            cmd.extend([
                "-c:v", "h264_amf",
                "-quality", "quality",
                "-rc", "cqp",
                "-qp_i", str(self.config.crf),
                "-qp_p", str(self.config.crf),
            ])
        elif encoder == "h264_qsv":
            cmd.extend([
                "-c:v", "h264_qsv",
                "-global_quality", str(self.config.crf),
            ])
        else:
            cmd.extend([
                "-c:v", "libx264",
                "-preset", "medium",
                "-crf", str(self.config.crf),
            ])

        # Video Filter Chain: Deinterlace / Decomb + Optional Resolution Downscaling
        vf_filters: List[str] = []
        deint_mode = (self.config.deinterlace or "auto").lower()
        is_src_interlaced = bool(probed and getattr(probed, "is_interlaced", False))

        if deint_mode == "auto":
            # Default: motion-adaptive bwdif decomb only on frames marked interlaced (deint=1)
            # If stream metadata explicitly flagged interlaced, apply bwdif=mode=send_frame:parity=auto:deint=all
            if is_src_interlaced:
                vf_filters.append("bwdif=mode=0:parity=-1:deint=0")
            else:
                vf_filters.append("bwdif=mode=0:parity=-1:deint=1")
        elif deint_mode in ("bwdif", "force", "always"):
            vf_filters.append("bwdif=mode=0:parity=-1:deint=0")
        elif deint_mode == "yadif":
            vf_filters.append("yadif=mode=0:parity=-1:deint=0")

        if self.config.max_height and probed and probed.height > self.config.max_height:
            vf_filters.append(f"scale=-2:{self.config.max_height}")

        if vf_filters:
            cmd.extend(["-vf", ",".join(vf_filters)])

        # Audio Track: copy when safe, transcode to AAC when source is PCM/ADPCM or incompatible with MP4
        has_audio = bool(probed and getattr(probed, "has_audio", True))
        audio_codec = (probed.audio_codec or "").lower() if probed else ""

        uneven_source = has_audio and audio_timestamps.is_uneven(audio_timestamps.drift_seconds(self.source_path))
        rebuilds_audio = uneven_source or self.config.audio_mode == "fix"

        if not has_audio:
            cmd.extend(["-an"])
        elif uneven_source:
            # Copying would carry the bad timestamps into the new file, and Premiere would still drift
            cmd.extend(audio_timestamps.FIX_AUDIO_ARGS)
        elif any(x in audio_codec for x in ("pcm", "adpcm", "raw")) or self.config.audio_mode == "aac":
            # PCM/raw audio inside AVI/WAV cannot be safely copied into standard MP4 without container errors
            cmd.extend(["-c:a", "aac", "-b:a", "320k"])
        else:
            cmd.extend(["-c:a", "copy"])

        # Web / Seek Optimization
        cmd.extend(["-movflags", "+faststart"])

        # Extra custom arguments
        if self.config.custom_args:
            cmd.extend(self.config.custom_args)

        if self.config.audio_mode == "fix":
            # Only the audio is wrong: the video stream is copied bit for bit
            cmd = [
                ffmpeg_bin, "-y", "-v", "error", "-progress", "pipe:1", "-i", self.source_path,
                "-map", "0:v:0", "-map", "0:a", "-c:v", "copy", *audio_timestamps.FIX_AUDIO_ARGS,
                "-movflags", "+faststart",
            ]

        cmd.append(self._temp_path)

        logger.info(f"Starting transcode: {' '.join(cmd)}")
        self.started.emit(self.source_path)

        t_start = time.time()
        prog = TranscodeProgress(total_seconds=total_duration)

        try:
            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                universal_newlines=True,
                creationflags=CREATE_NO_WINDOW
            )

            # Read machine-readable stdout progress in real-time
            for line in self._proc.stdout:
                if self._cancelled:
                    break
                line = line.strip()
                if not line or "=" not in line:
                    continue

                key, val = line.split("=", 1)
                key = key.strip()
                val = val.strip()

                if key == "frame":
                    try:
                        prog.frame = int(val)
                    except ValueError:
                        pass
                elif key == "fps":
                    try:
                        prog.fps = float(val)
                    except ValueError:
                        pass
                elif key == "total_size":
                    try:
                        prog.size_kb = int(val) // 1024
                    except ValueError:
                        pass
                elif key == "out_time_us":
                    try:
                        prog.time_seconds = max(0.0, float(val) / 1_000_000.0)
                        if total_duration > 0:
                            prog.percent = min(99.0, (prog.time_seconds / total_duration) * 100.0)
                            if prog.speed > 0:
                                rem_sec = max(0.0, (total_duration - prog.time_seconds) / prog.speed)
                                prog.eta_seconds = rem_sec
                    except ValueError:
                        pass
                elif key == "speed":
                    try:
                        speed_val = val.rstrip("x").strip()
                        prog.speed = float(speed_val) if speed_val != "N/A" else 1.0
                    except ValueError:
                        pass
                elif key == "progress" and val == "end":
                    prog.percent = 100.0
                    prog.eta_seconds = 0.0

                # Format status string
                status_txt = f"{prog.percent:.1f}% | {prog.speed:.1f}x ({prog.fps:.0f} FPS)"
                if prog.eta_seconds > 0:
                    mins = int(prog.eta_seconds // 60)
                    secs = int(prog.eta_seconds % 60)
                    status_txt += f" | ETA {mins:02d}:{secs:02d}"

                self.progress.emit(prog.percent, status_txt, prog)

            self._proc.wait()

            if self._cancelled:
                self._cleanup_temp()
                self.cancelled.emit()
                return

            if self._proc.returncode != 0:
                err = self._proc.stderr.read() if self._proc.stderr else "Unknown error"
                self._cleanup_temp()
                self.finished.emit(False, f"FFmpeg failed with exit code {self._proc.returncode}: {err}", "Transcode failed.")
                return

            # Verification: Check temp file health
            if not os.path.isfile(self._temp_path) or os.path.getsize(self._temp_path) < 1000:
                self._cleanup_temp()
                self.finished.emit(False, "Generated file is empty or missing", "Invalid output file.")
                return

            # Never swap the original for a "fixed" file that is still uneven
            if rebuilds_audio:
                after = audio_timestamps.drift_seconds(self._temp_path)
                if after is None or audio_timestamps.is_uneven(after):
                    self._cleanup_temp()
                    self.finished.emit(False, "The audio is still uneven after the fix, so the original was left as it was", "Audio fix failed.")
                    return

            # If replace_original is False, rename to final output_path or sibling _CFR.mp4
            if not self.config.replace_original:
                dest = self.output_path or os.path.join(src_dir, f"{src_name}_CFR.mp4")
                if os.path.exists(dest):
                    send_to_recycle_bin(dest)
                os.replace(self._temp_path, dest)
                dur_ms = time.time() - t_start
                self.finished.emit(True, dest, f"Transcoded successfully in {dur_ms:.1f}s ({prog.speed:.1f}x speed)")
                return

            # Perform atomic replace with Windows Recycle Bin (ensuring output is ALWAYS modern .mp4)
            success, final_path_or_err = perform_atomic_replace(self.source_path, self._temp_path)
            if success:
                dur_ms = time.time() - t_start
                self.finished.emit(True, final_path_or_err, f"Replaced with CFR .mp4 file in {dur_ms:.1f}s ({prog.speed:.1f}x speed)")
            else:
                self.finished.emit(False, final_path_or_err, "Failed to replace original file.")

        except Exception as e:
            logger.error(f"Transcode exception: {e}")
            self._cleanup_temp()
            self.finished.emit(False, str(e), "Exception during transcode.")

    def cancel(self):
        """Immediately terminates the FFmpeg process and cleans up."""
        self._cancelled = True
        if self._proc:
            try:
                self._proc.terminate()
                self._proc.kill()
            except Exception:
                pass
        self._cleanup_temp()

    def _cleanup_temp(self):
        if self._temp_path and os.path.isfile(self._temp_path):
            try:
                os.remove(self._temp_path)
            except Exception:
                pass


def perform_atomic_replace(source_path: str, temp_path: str) -> Tuple[bool, str]:
    """
    Safely replaces source_path with temp_path:
    1. Tests whether source_path is locked by Premiere Pro or another process.
    2. Calculates target_path (ALWAYS .mp4 container, never keeping .avi / .mkv / etc.).
    3. Moves source_path (and any conflicting older target .mp4) to Windows Recycle Bin via native Win32 ctypes.
    4. Renames temp_path to target_path (.mp4).
    5. Invalidates media probe caches for both source and target.
    Returns (True, target_path) on success, or (False, error_msg) on failure.
    """
    if not os.path.isfile(temp_path):
        return False, "Temporary transcoded file does not exist."

    if is_file_locked(source_path):
        return False, f"File is currently open or locked by Premiere Pro / Media Player: {os.path.basename(source_path)}"

    # Target output MUST always be modern .mp4 (never ancient .avi or .mkv container)
    src_dir = os.path.dirname(os.path.abspath(source_path))
    src_stem, src_ext = os.path.splitext(os.path.basename(source_path))
    target_path = os.path.join(src_dir, f"{src_stem}.mp4")

    # If target .mp4 already exists and is a different file on disk than source
    if os.path.normcase(os.path.abspath(target_path)) != os.path.normcase(os.path.abspath(source_path)):
        if os.path.isfile(target_path):
            if is_file_locked(target_path):
                return False, f"Existing target file is currently locked by Premiere Pro: {os.path.basename(target_path)}"
            if not send_to_recycle_bin(target_path):
                return False, f"Could not move existing target .mp4 to Windows Recycle Bin: {target_path}"

    # 1. Send original source file (e.g. .avi) to Windows Recycle Bin
    if not send_to_recycle_bin(source_path):
        return False, f"Could not move original file to Windows Recycle Bin: {source_path}"

    # 2. Rename temporary .mp4 file to target .mp4 path
    try:
        os.replace(temp_path, target_path)
    except Exception as e:
        logger.error(f"Failed to rename temp file to target .mp4: {e}")
        return False, f"Failed to rename transcode output to target .mp4: {e}"

    # 3. Invalidate MediaProbe database cache for both source and target
    try:
        from .media_probe import probe_media_file
        from .database import db
        db.delete_media_probe(source_path)
        if os.path.normcase(os.path.abspath(target_path)) != os.path.normcase(os.path.abspath(source_path)):
            db.delete_media_probe(target_path)
        probe_media_file(target_path, use_cache=False)
    except Exception as e:
        logger.warning(f"Could not refresh media probe cache after replacement: {e}")

    logger.info(f"Successfully replaced '{os.path.basename(source_path)}' with CFR .mp4 transcode: {target_path}")
    return True, target_path
