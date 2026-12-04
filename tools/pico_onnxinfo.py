"""Minimal ONNX ModelProto reader (pure python, no numpy / no onnx package).

Reads just enough of the protobuf to print: ir_version, producer, opset imports,
graph name, node count, initializer count, and the name/type/shape of every
graph input and output - i.e. the part that identifies which model this is.

    python tools/pico_onnxinfo.py model.onnx [model2.onnx ...]
"""
import hashlib
import struct
import sys


def _varint(b, i):
    r = s = 0
    while True:
        x = b[i]
        i += 1
        r |= (x & 0x7F) << s
        if not x & 0x80:
            return r, i
        s += 7


def _fields(b):
    i, out = 0, []
    while i < len(b):
        k, i = _varint(b, i)
        f, w = k >> 3, k & 7
        if w == 0:
            v, i = _varint(b, i)
        elif w == 1:
            v = b[i:i + 8]; i += 8
        elif w == 2:
            n, i = _varint(b, i)
            v = b[i:i + n]; i += n
        elif w == 5:
            v = b[i:i + 4]; i += 4
        else:
            raise ValueError('unsupported wire type %d' % w)
        out.append((f, w, v))
    return out


ELEM_TYPE = {1: 'float32', 2: 'uint8', 3: 'int8', 4: 'uint16', 5: 'int16',
             6: 'int32', 7: 'int64', 8: 'string', 9: 'bool', 10: 'float16',
             11: 'double', 12: 'uint32', 13: 'uint64'}


def _shape(b):
    dims = []
    for f, w, v in _fields(b):
        if f == 1:
            d = None
            for f2, w2, v2 in _fields(v):
                if f2 == 1:
                    d = v2
                elif f2 == 2:
                    d = v2.decode()
            dims.append(d)
    return dims


def _value_info(b):
    name = et = dims = None
    for f, w, v in _fields(b):
        if f == 1:
            name = v.decode('utf-8', 'replace')
        elif f == 2:
            for f2, w2, v2 in _fields(v):
                if f2 == 1:  # TypeProto.tensor_type
                    for f3, w3, v3 in _fields(v2):
                        if f3 == 1:
                            et = v3 if isinstance(v3, int) else struct.unpack('<I', v3)[0]
                        elif f3 == 2:
                            dims = _shape(v3)
    return name, ELEM_TYPE.get(et, et), dims


def parse(path):
    b = open(path, 'rb').read()
    meta, graph, opsets = {}, None, []
    for f, w, v in _fields(b):
        if f == 1:
            meta['ir_version'] = v
        elif f == 2:
            meta['producer'] = v.decode()
        elif f == 3:
            meta['producer_version'] = v.decode()
        elif f == 4:
            meta['domain'] = v.decode()
        elif f == 6:
            meta['doc'] = v.decode()
        elif f == 7:
            graph = v
        elif f == 8:
            d = {}
            for f2, w2, v2 in _fields(v):
                if f2 == 1:
                    d['domain'] = v2.decode()
                elif f2 == 2:
                    d['version'] = v2
            opsets.append(d)
    g = {'input': [], 'output': [], 'nodes': 0, 'inits': 0, 'name': None}
    ops = {}
    for f, w, v in _fields(graph):
        if f == 1:
            g['nodes'] += 1
            for f2, w2, v2 in _fields(v):
                if f2 == 4:
                    op = v2.decode()
                    ops[op] = ops.get(op, 0) + 1
        elif f == 2:
            g['name'] = v.decode()
        elif f == 5:
            g['inits'] += 1
        elif f == 11:
            g['input'].append(_value_info(v))
        elif f == 12:
            g['output'].append(_value_info(v))
    return meta, opsets, g, ops


def report(path, label=None):
    meta, opsets, g, ops = parse(path)
    raw = open(path, 'rb').read()
    out = ['# %s' % (label or path),
           '# %d bytes  sha256 %s' % (len(raw), hashlib.sha256(raw).hexdigest()),
           '',
           'producer   : %s  version=%r' % (meta.get('producer'), meta.get('producer_version')),
           'ir_version : %s' % meta.get('ir_version'),
           'opset      : %s' % ', '.join(
               '%s@%s' % (o.get('domain') or 'ai.onnx', o.get('version')) for o in opsets),
           'graph      : %s   (%d nodes, %d initializers)' % (g['name'], g['nodes'], g['inits']),
           '',
           'inputs']
    for n, t, d in g['input']:
        out.append('   %-28s %-8s %s' % (n, t, d))
    out.append('outputs')
    for n, t, d in g['output']:
        out.append('   %-28s %-8s %s' % (n, t, d))
    out += ['',
            'operators  : ' + ', '.join('%s x%d' % (k, v)
                                        for k, v in sorted(ops.items(), key=lambda x: -x[1])),
            '']
    return '\n'.join(out)


if __name__ == '__main__':
    for p in sys.argv[1:]:
        print(report(p))
