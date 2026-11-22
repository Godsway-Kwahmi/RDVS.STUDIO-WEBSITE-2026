import argparse
import os
from pathlib import Path
import subprocess
import tempfile
import imageio_ffmpeg

BASE_DIR = str(Path(__file__).resolve().parent.parent)
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()

VIDEOS_TO_PROCESS = [
    # (rel_src, rel_mobile_out, rel_desktop_out_if_needed, is_already_portrait)
    ('assets/videos/tower-cascades/tower-cascades.mp4', 'assets/videos/tower-cascades/tower-cascades-mobile.mp4', None, False),
    ('assets/videos/d-e-t-a-i-l-s/details-film.mp4', 'assets/videos/d-e-t-a-i-l-s/details-film-mobile.mp4', None, False),
    ('assets/videos/funko-ridge/funko-terrace.mp4', 'assets/videos/funko-ridge/funko-terrace-mobile.mp4', None, False),
    ('assets/videos/5aap/5aap-progress.mp4', 'assets/videos/5aap/5aap-progress-mobile.mp4', 'assets/videos/5aap/5aap-progress-desktop.mp4', True),
    ('assets/videos/1957/1957-lounge.mp4', 'assets/videos/1957/1957-lounge-mobile.mp4', None, False),
    ('assets/videos/csm-interiors/csm-interiors.mp4', 'assets/videos/csm-interiors/csm-interiors-mobile.mp4', None, False),
    ('assets/videos/1981/1981-film.mp4', 'assets/videos/1981/1981-film-mobile.mp4', None, False),
    ('assets/videos/ceeander/ceeander-motion.mp4', 'assets/videos/ceeander/ceeander-motion-mobile.mp4', None, False),
    ('assets/videos/trumpet-africa-ident/trumpet-africa.mp4', 'assets/videos/trumpet-africa-ident/trumpet-africa-mobile.mp4', None, False),
    ('assets/videos/hfc-tvc/hfc-commercial.mp4', 'assets/videos/hfc-tvc/hfc-commercial-mobile.mp4', None, False),
    ('assets/videos/moty/moty-intro.mp4', 'assets/videos/moty/moty-intro-mobile.mp4', None, False),
    ('assets/videos/viasat1-breakfast-show/viasat1-titles.mp4', 'assets/videos/viasat1-breakfast-show/viasat1-titles-mobile.mp4', None, False),
]

def has_audio_stream(input_file):
    cmd = [FFMPEG, '-i', input_file]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return 'Audio:' in res.stderr

def encode_webm_vp9(src_path, dst_path, vf, has_audio):
    log_prefix = os.path.join(tempfile.gettempdir(), f"rdvs_vp9_{os.getpid()}_{abs(hash(dst_path))}")
    try:
        p1 = [
            FFMPEG, '-y', '-hide_banner', '-loglevel', 'error',
            '-i', src_path, '-vf', vf,
            '-c:v', 'libvpx-vp9', '-b:v', '0', '-crf', '24', '-pix_fmt', 'yuv420p',
            '-row-mt', '1', '-tile-columns', '2', '-threads', '4', '-cpu-used', '4',
            '-pass', '1', '-passlogfile', log_prefix, '-an', '-f', 'null', os.devnull,
        ]
        res1 = subprocess.run(p1, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res1.returncode != 0:
            print(f"[ERROR VP9 PASS 1] {src_path}: {res1.stderr[-400:]}")
            return
        p2 = [
            FFMPEG, '-y', '-hide_banner', '-loglevel', 'error',
            '-i', src_path, '-vf', vf,
            '-c:v', 'libvpx-vp9', '-b:v', '0', '-crf', '24', '-pix_fmt', 'yuv420p',
            '-row-mt', '1', '-tile-columns', '2', '-threads', '4', '-cpu-used', '2',
            '-pass', '2', '-passlogfile', log_prefix,
        ]
        if has_audio:
            p2.extend(['-c:a', 'libopus', '-b:a', '128k'])
        else:
            p2.append('-an')
        p2.append(dst_path)
        res2 = subprocess.run(p2, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res2.returncode != 0:
            print(f"[ERROR VP9 PASS 2] {src_path}: {res2.stderr[-400:]}")
        else:
            print(f"[SUCCESS VP9] Created {dst_path} ({os.path.getsize(dst_path)} bytes)")
    finally:
        for fn in (f"{log_prefix}-0.log",):
            if os.path.exists(fn):
                os.unlink(fn)


def convert_to_portrait(src_path, dst_path, is_already_portrait=False, emit_webm=False):
    has_audio = has_audio_stream(src_path)

    if is_already_portrait:
        # Scale/pad to 720x1280 (9:16)
        vf = "scale=720:1280:force_original_aspect_ratio=decrease,pad=720:1280:(ow-iw)/2:(oh-ih)/2"
    else:
        # Center-crop to 9:16 and scale to 720x1280
        # Use floor to ensure even crop
        vf = "crop='floor(ih*9/16/2)*2':ih:'(iw-floor(ih*9/16/2)*2)/2':0,scale=720:1280"

    if os.path.exists(dst_path):
        print(f"[EXISTS PORTRAIT] {dst_path}")
    else:
        cmd = [
            FFMPEG, '-y',
            '-i', src_path,
            '-vf', vf,
            '-c:v', 'libx264',
            '-profile:v', 'high',
            '-level', '4.1',
            '-pix_fmt', 'yuv420p',
            '-crf', '18',
            '-preset', 'slow',
            '-movflags', '+faststart'
        ]
        if has_audio:
            cmd.extend(['-c:a', 'aac', '-b:a', '128k', '-ar', '44100'])
        else:
            cmd.append('-an')

        cmd.append(dst_path)

        print(f"[CONVERTING PORTRAIT] {src_path} -> {dst_path}...")
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res.returncode != 0:
            print(f"[ERROR] Failed to convert {src_path}: {res.stderr[-400:]}")
        else:
            print(f"[SUCCESS PORTRAIT] Created {dst_path} ({os.path.getsize(dst_path)} bytes)")

    if emit_webm:
        webm_dst = os.path.splitext(dst_path)[0] + ".webm"
        if not os.path.exists(webm_dst):
            encode_webm_vp9(src_path, webm_dst, vf, has_audio)


def convert_to_widescreen(src_path, dst_path, emit_webm=False):
    has_audio = has_audio_stream(src_path)
    # Fit portrait into 1280x720 16:9 with subtle blurred backdrop
    # Filter complex: split into background (blurred, scaled 16:9) and foreground (sharp portrait centered)
    filter_complex = (
        "[0:v]scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720,boxblur=20:5[bg];"
        "[0:v]scale=-1:720[fg];"
        "[bg][fg]overlay=(W-w)/2:(H-h)/2[outv]"
    )

    if os.path.exists(dst_path):
        print(f"[EXISTS WIDESCREEN] {dst_path}")
    else:
        cmd = [
            FFMPEG, '-y',
            '-i', src_path,
            '-filter_complex', filter_complex,
            '-map', '[outv]',
            '-c:v', 'libx264',
            '-profile:v', 'high',
            '-level', '4.1',
            '-pix_fmt', 'yuv420p',
            '-crf', '18',
            '-preset', 'slow',
            '-movflags', '+faststart'
        ]
        if has_audio:
            cmd.extend(['-map', '0:a?', '-c:a', 'aac', '-b:a', '128k'])
        else:
            cmd.append('-an')

        cmd.append(dst_path)

        print(f"[CONVERTING WIDESCREEN] {src_path} -> {dst_path}...")
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res.returncode != 0:
            print(f"[ERROR] Failed to create widescreen {src_path}: {res.stderr[-400:]}")
        else:
            print(f"[SUCCESS WIDESCREEN] Created {dst_path} ({os.path.getsize(dst_path)} bytes)")

    if emit_webm:
        webm_dst = os.path.splitext(dst_path)[0] + ".webm"
        if not os.path.exists(webm_dst):
            encode_webm_vp9(dst_path, webm_dst, "scale=trunc(iw/2)*2:trunc(ih/2)*2", has_audio)

def main():
    parser = argparse.ArgumentParser(description="Generate responsive mobile & widescreen slide videos.")
    parser.add_argument("--webm", action="store_true", help="Also emit 2-pass VP9 .webm siblings.")
    args = parser.parse_args()

    print("=== Processing Responsive Slide Videos ===")
    for rel_src, rel_mobile, rel_desktop, is_already_portrait in VIDEOS_TO_PROCESS:
        src = os.path.join(BASE_DIR, rel_src.replace('/', os.sep))
        dst_mob = os.path.join(BASE_DIR, rel_mobile.replace('/', os.sep))

        if not os.path.exists(src):
            print(f"[MISSING SRC] {src}")
            continue

        convert_to_portrait(src, dst_mob, is_already_portrait, emit_webm=args.webm)

        if rel_desktop:
            dst_desk = os.path.join(BASE_DIR, rel_desktop.replace('/', os.sep))
            convert_to_widescreen(src, dst_desk, emit_webm=args.webm)

if __name__ == '__main__':
    main()
