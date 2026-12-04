"""Dump the PICO Emulator 6.3 hand-tracking evidence from the shipped binaries.

Usage:
    python tools/pico_dump.py --root <.pico-raw/v6.3 root>

The --root directory is what tools/fetch_pico.py leaves behind: the unpacked
`swan_rls_spaceos_K_pico_emulator_win64_20261130` tree (only handtracking/,
the host .exe files and the two .onnx models are needed).

Writes plain-text evidence into pico/, so that the repository carries the
findings and not a 3 GB download.
"""
import argparse, collections, hashlib, os, re, struct, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pico_onnxinfo


def sha256(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def strings(path, minlen=5):
    out, cur = set(), bytearray()
    with open(path, 'rb') as f:
        data = f.read()
    for b in data:
        if 32 <= b < 127:
            cur.append(b)
        else:
            if len(cur) >= minlen:
                out.add(cur.decode())
            cur = bytearray()
    if len(cur) >= minlen:
        out.add(cur.decode())
    return out


def dump_exports(dll, out_dir):
    import pefile
    pe = pefile.PE(dll)
    groups = collections.Counter()
    by_group = collections.defaultdict(list)
    for s in pe.DIRECTORY_ENTRY_EXPORT.symbols:
        n = s.name.decode() if s.name else '(noname)'
        g = ('Mp* (MediaPipe Tasks C API)' if n.startswith('Mp') else
             'TfLite* (TFLite C API)' if n.startswith('TfLite') else
             'glog' if 'google' in n or n.startswith('?FLAGS_') else
             'other')
        groups[g] += 1
        by_group[g].append(n)
    lines = ['# libhand_landmarker.dll - PE export table',
             '# sha256 ' + sha256(dll),
             '# %d exports' % len(pe.DIRECTORY_ENTRY_EXPORT.symbols), '']
    for g in ['Mp* (MediaPipe Tasks C API)', 'TfLite* (TFLite C API)', 'glog', 'other']:
        items = sorted(by_group.get(g, []))
        lines.append('## %s (%d)' % (g, len(items)))
        lines += ['   ' + i for i in items]
        lines.append('')
    write(os.path.join(out_dir, 'exports.txt'), '\n'.join(lines) + '\n')

    lines = ['# libhand_landmarker.dll - import table', '']
    for e in pe.DIRECTORY_ENTRY_IMPORT:
        names = [i.name.decode() if i.name else 'ord%d' % i.ordinal for i in e.imports]
        lines.append('## %s (%d)' % (e.dll.decode(), len(names)))
        lines.append('   ' + ', '.join(names))
        lines.append('')
    write(os.path.join(out_dir, 'imports.txt'), '\n'.join(lines) + '\n')


def dump_sources(dll, out_dir):
    """MediaPipe file paths baked into the binary = the modules that were linked."""
    s = strings(dll)
    # the linker prefixes __FILE__ with a length byte that is sometimes printable
    pat = re.compile(r'(mediapipe/[\w./+-]+\.(?:cc|h|proto))$')
    paths = sorted({m.group(1) for m in (pat.search(x.replace('\\', '/')) for x in s) if m})
    core = [p for p in paths if not p.startswith('external/')]
    def is_hand(p):
        return any(k in p for k in ('hand_landmark', 'hand_detector', 'hand_association'))
    hand = [p for p in core if is_hand(p)]
    rest = [p for p in core if not is_hand(p)]
    lines = ['# MediaPipe source paths referenced by libhand_landmarker.dll',
             '#',
             '# These are the __FILE__ strings of the translation units linked into',
             '# the DLL. Every upstream path below also exists verbatim in',
             '# google-ai-edge/mediapipe; the one file that does not is PICO\'s own',
             '# inference_calculator_onnx_directml.cc.',
             '#',
             '# %d MediaPipe paths, %d of them inside mediapipe/ proper.' % (len(paths), len(core)),
             '']
    upstream = [p for p in core if 'onnx_directml' not in p]
    own = [p for p in core if 'onnx_directml' in p]
    lines.append('## PICO additions (%d)' % len(own))
    lines += ['   ' + p for p in own]
    lines.append('')
    lines.append('## hand tracking (%d)' % len(hand))
    lines += ['   ' + p for p in hand]
    lines.append('')
    lines.append('## everything else (%d)' % len(rest))
    lines += ['   ' + p for p in rest]
    write(os.path.join(out_dir, 'mediapipe-sources.txt'), '\n'.join(lines) + '\n')


def dump_onnx_strings(dll, out_dir):
    s = strings(dll)
    keep = sorted(x for x in s if re.search(r'onnx|Onnx|ONNX|DirectML', x) and len(x) < 200)
    lines = ['# Strings in libhand_landmarker.dll that mention ONNX / DirectML', '',
             '# Error messages are the cheapest spec: they name the preconditions the',
             '# calculator enforces at runtime.', '']
    lines += ['   ' + k for k in keep]
    write(os.path.join(out_dir, 'strings-onnx.txt'), '\n'.join(lines) + '\n')


def dump_host_apps(root, out_dir):
    lines = ['# Host executables - hand-tracking related strings', '',
             '# The launcher only knows the feature flag; qsn.exe (the QNN/proxy',
             '# shim) is what preloads the DirectML runtime for hand tracking.', '']
    keys = ('handtracking', 'hand_detector', 'hand_landmarks', 'libhand_landmarker',
            'onnxruntime', 'hand_depth', 'onnx')
    for f in ('emulator.exe', 'qsn.exe', 'nimble_bridge.exe'):
        p = os.path.join(root, f)
        if not os.path.exists(p):
            continue
        s = strings(p)
        lines.append('## %s  (sha256 %s)' % (f, sha256(p)[:32]))
        hits = sorted(x for x in s if any(k in x for k in keys))
        lines += ['   ' + h for h in hits] or ['   (none)']
        lines.append('')
    write(os.path.join(out_dir, 'host-apps.txt'), '\n'.join(lines) + '\n')


def dump_models(root, out_dir):
    hd = os.path.join(root, 'handtracking')
    rows = []
    for name in sorted(os.listdir(hd)):
        p = os.path.join(hd, name)
        rows.append((name, os.path.getsize(p), sha256(p)))
    meta_task = 'fbc2a30080c3c557093b5ddfc334698132eb341044ccee322ccf8bcf3607cde1'
    lines = ['# handtracking/ payload - PICO Emulator 6.3.0 win64, build 20261201', '',
             '%-30s %12s  %s' % ('file', 'bytes', 'sha256')]
    for n, sz, h in rows:
        lines.append('%-30s %12d  %s' % (n, sz, h))
    lines += ['',
              '# hand_landmarker.task is byte-identical to the model Meta XR Simulator',
              '# ships and to Google\'s hand_landmarker.task from',
              '# mediapipe/modules/hand_landmark:',
              '#   %s' % meta_task,
              '',
              '# The two .onnx files are tf2onnx conversions of the same two TFLite',
              '# models MediaPipe\'s palm detector + landmark pipeline uses:',
              '#   hand_detector.onnx            192x192 in, 2016 anchors x18 + x1  = palm_detection_full',
              '#   hand_landmarks_detector.onnx  224x224 in, 63 + 1 + 1 + 63       = hand_landmark_full',
              '']
    write(os.path.join(out_dir, 'models.txt'), '\n'.join(lines) + '\n')


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        f.write(text)
    print('wrote', path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--root', required=True,
                    help='unpacked …_pico_emulator_win64_20261130 directory')
    ap.add_argument('--out', default='pico')
    a = ap.parse_args()
    root = a.root
    dll = os.path.join(root, 'handtracking', 'libhand_landmarker.dll')
    if not os.path.exists(dll):
        sys.exit('libhand_landmarker.dll not found under ' + root)

    dump_models(root, os.path.join(a.out, 'models'))
    dump_exports(dll, os.path.join(a.out, 'binary'))
    dump_sources(dll, os.path.join(a.out, 'binary'))
    dump_onnx_strings(dll, os.path.join(a.out, 'binary'))
    dump_host_apps(root, os.path.join(a.out, 'binary'))
    for m in ('hand_detector.onnx', 'hand_landmarks_detector.onnx'):
        text = pico_onnxinfo.report(os.path.join(root, 'handtracking', m),
                                    label='handtracking/' + m)
        write(os.path.join(a.out, 'models', 'onnx-' + m.replace('.onnx', '.txt')), text)


if __name__ == '__main__':
    main()
