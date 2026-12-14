"""Package the unwrapped zImage and module tree from a separate build host."""
import gzip
import hashlib
import sys
import tarfile
from pathlib import Path

def package(image, modules):
    if image.read_bytes()[36:40] != bytes.fromhex('18286f01'):
        raise ValueError("ARM zImage required")
    files = [(image, 'zImage')]
    for path in sorted(modules.rglob('*')):
        if path.is_symlink() and path.name in ('build', 'source') and path.parent == modules:
            continue
        if path.is_symlink():
            raise ValueError(path)
        if path.is_file():
            files.append((path, 'modules/' + path.relative_to(modules).as_posix()))
    with open('diag1.tgz', 'xb') as out:
        with gzip.GzipFile(filename='', mode='wb', fileobj=out, mtime=0, compresslevel=6) as buf:
            with tarfile.open(mode='w|', fileobj=buf, format=tarfile.USTAR_FORMAT) as t:
                for path, name in files:
                    entry = tarfile.TarInfo(name)
                    entry.size = path.stat().st_size
                    with path.open('rb') as fp:
                        t.addfile(entry, fp)
    print('files', len(files), 'uncompressed', sum(p.stat().st_size for p,n in files))
    data = Path('diag1.tgz').read_bytes()
    print(len(data), hashlib.sha256(data).hexdigest())
    for i, start in enumerate(range(0, len(data), 4 * 1024**2)):
        part = data[start:start + 4 * 1024**2]
        name = 'diag1.part' + str(i)
        with open(name, 'xb') as fp:
            fp.write(part)
        print(name, len(part), hashlib.sha256(part).hexdigest())

if __name__ == '__main__':
    package(Path(sys.argv[1]), Path(sys.argv[2]))
