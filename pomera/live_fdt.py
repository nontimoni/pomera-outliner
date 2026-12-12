"""Bounded structural checks on an in-memory DM200 flattened device tree."""
import struct

LIMIT = 1024 * 1024
MODEL = b'King Jim Pomera DM200\x00'
BEGIN_NODE, END_NODE, PROP, NOP, END = 1, 2, 3, 4, 9


def check(data, cmdline):
    """Return only coarse facts. No device addresses, boot strings or tree digest."""
    if not 40 <= len(data) <= LIMIT:
        raise ValueError()
    magic, size, tree, strings, reserve, version, compat, _, nstrings, ntree = (
        struct.unpack_from('>10I', data))
    end = tree + ntree
    if (magic != 0xd00dfeed or size != len(data) or version != 17
            or compat not in (16, 17) or reserve % 8 or tree % 4 or ntree % 4
            or not 40 <= reserve < tree < end <= strings < strings + nstrings <= size):
        raise ValueError()
    while reserve + 16 <= tree:
        if data[reserve:reserve + 16] == bytes(16):
            break
        reserve += 16
    else:
        raise ValueError()

    pos = tree
    stack = []
    seen_root = False
    model = args = None
    initrd = set()
    while pos + 4 <= end:
        token, = struct.unpack_from('>I', data, pos)
        pos += 4
        if token == BEGIN_NODE:
            stop = data.find(b'\x00', pos, end)
            if stop < 0 or len(stack) >= 64:
                raise ValueError()
            name = data[pos:stop]
            if not stack:
                if seen_root or name:
                    raise ValueError()
                seen_root = True
            elif not name:
                raise ValueError()
            stack.append(name)
            pos = (stop + 4) & ~3
        elif token == END_NODE and stack:
            stack.pop()
        elif token == PROP and stack and pos + 8 <= end:
            length, offset = struct.unpack_from('>II', data, pos)
            pos += 8
            # Device trees can reuse substrings in the property name table.
            start = strings + offset
            stop = data.find(b'\x00', start, min(start + 256, strings + nstrings))
            if stop <= start or length > end - pos:
                raise ValueError()
            key = data[start:stop]
            if len(stack) == 1 and key == b'model':
                if model is not None:
                    raise ValueError()
                model = data[pos:pos + length]
            if stack == [b'', b'chosen']:
                if key == b'bootargs':
                    if args is not None or not length or data[pos + length - 1] != 0:
                        raise ValueError()
                    args = data[pos:pos + length - 1]
                    if b'\x00' in args:
                        raise ValueError()
                elif key in (b'linux,initrd-start', b'linux,initrd-end'):
                    initrd.add(key)
            pos = (pos + length + 3) & ~3
        elif token == NOP:
            continue
        elif token == END and not stack and seen_root and pos == end:
            return dict(status='checked', size=size, version=version,
                        model_matches=None if model is None else model == MODEL,
                        bootargs_present=args is not None,
                        cmdline_matches=None if args is None or cmdline is None else args == cmdline,
                        initrd_markers=len(initrd))
        else:
            raise ValueError()
    raise ValueError()
