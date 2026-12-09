class QImage:
    def __init__(self, path=None):
        self.data = b""
        if path:
            try:
                with open(path, "rb") as f:
                    self.data = f.read()
            except OSError:
                pass
    @staticmethod
    def fromData(b):
        q = QImage()
        q.data = bytes(b)
        return q
    def isNull(self):
        # like Qt: only real picture data loads (JPEG / PNG / GIF / BMP signatures)
        return not self.data or not self.data[:4].startswith((b"\xff\xd8", b"\x89PNG", b"GIF8", b"BM"))
    def scaled(self, *a):
        return self
    def save(self, buf, fmt, quality=-1):
        buf.ba.b[:] = self.data
        return True

class QDesktopServices:
    opened = []
    @staticmethod
    def openUrl(url):
        QDesktopServices.opened.append(url)
        return True
