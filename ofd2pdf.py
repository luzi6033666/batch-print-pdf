# -*- coding: utf-8 -*-
"""
把 OFD (GB/T 33190-2016) 转成 PDF, 供 batch-print-pdf 打印用.

只依赖 cairo / GdkPixbuf 和系统里的 FreeType、Fontconfig (GTK 自带), 不需要额外的包.
文字按字形轮廓画成矢量, 打印清晰, 但转出来的 PDF 不能搜索文字.
不验证电子签章是否有效, 只把印章图案画出来.
"""
import ctypes
import io
import math
import posixpath
import re
import sys
import zipfile
import xml.etree.ElementTree as ET

MM = 72 / 25.4
MAX_DEPTH = 8


class OfdError(Exception):
    pass


def warn(msg):
    print(f"[ofd2pdf] {msg}", file=sys.stderr)


# ---------------------- XML 小工具 ----------------------

def tag(el):
    return el.tag.rsplit("}", 1)[-1] if isinstance(el.tag, str) else ""


def child(el, name):
    if el is not None:
        for c in el:
            if tag(c) == name:
                return c
    return None


def children(el, name):
    return [c for c in el if tag(c) == name] if el is not None else []


def text_of(el, name=None):
    if name:
        el = child(el, name)
    return (el.text or "").strip() if el is not None else ""


def floats(s):
    out = []
    for t in (s or "").replace(",", " ").split():
        try:
            out.append(float(t))
        except ValueError:
            pass
    return out


def num(el, name, default):
    v = floats(el.get(name))
    return v[0] if v else default


def flag(el, name, default):
    v = el.get(name)
    return default if v is None else v.strip().lower() in ("true", "1")


def box_of(s):
    v = floats(s)
    return v if len(v) == 4 else None


# ---------------------- 压缩包 ----------------------

class Package:
    def __init__(self, data):
        try:
            self.zip = zipfile.ZipFile(data)
        except (zipfile.BadZipFile, OSError) as e:
            raise OfdError("文件损坏或不是有效的 OFD") from e
        # 有的软件写的路径用反斜杠, 或大小写跟引用不一致
        self.names = {n.replace("\\", "/").lstrip("/").lower(): n for n in self.zip.namelist()}
        if "encryptions.xml" in self.names:
            raise OfdError("加密的 OFD")

    def find(self, base, loc):
        """base 是引用者所在目录. 返回包内路径, 找不到返回 None."""
        loc = (loc or "").strip().replace("\\", "/")
        if not loc:
            return None
        candidates = [loc.lstrip("/")] if loc.startswith("/") else [posixpath.join(base, loc), loc]
        for c in candidates:
            c = posixpath.normpath(c).lstrip("/")
            if c.lower() in self.names:
                return c
        return None

    def read(self, path):
        try:
            return self.zip.read(self.names[path.lower()])
        except (KeyError, RuntimeError, zipfile.BadZipFile) as e:
            raise OfdError(f"读不出 {path}") from e

    def xml(self, path):
        try:
            return ET.fromstring(self.read(path))
        except ET.ParseError as e:
            raise OfdError(f"{path} 内容损坏") from e


# ---------------------- 字体 ----------------------

class Fonts:
    """用 FreeType 打开字体, 再交给 cairo. pycairo 没有这个接口, 只能走 ctypes."""

    # 标准字体名 -> 系统里可能装的同类字体
    ALIASES = {
        "宋": ["SimSun", "NSimSun", "宋体", "Noto Serif CJK SC", "Source Han Serif SC"],
        "楷": ["KaiTi", "KaiTi_GB2312", "楷体", "AR PL UKai CN", "Noto Serif CJK SC"],
        "仿宋": ["FangSong", "FangSong_GB2312", "仿宋", "Noto Serif CJK SC"],
        "黑": ["SimHei", "黑体", "Noto Sans CJK SC", "Source Han Sans SC"],
    }
    KEYS = (("仿宋", "仿宋"), ("fangsong", "仿宋"), ("楷", "楷"), ("kaiti", "楷"),
            ("宋", "宋"), ("simsun", "宋"), ("song", "宋"), ("黑", "黑"), ("simhei", "黑"))

    def __init__(self):
        self.ft = ctypes.CDLL("libfreetype.so.6")
        self.fc = ctypes.CDLL("libfontconfig.so.1")
        self.cairo = ctypes.CDLL("libcairo.so.2")
        p, i, s = ctypes.c_void_p, ctypes.c_int, ctypes.c_char_p
        self.ft.FT_New_Memory_Face.argtypes = [p, s, ctypes.c_long, ctypes.c_long, ctypes.POINTER(p)]
        self.ft.FT_New_Face.argtypes = [p, s, ctypes.c_long, ctypes.POINTER(p)]
        self.ft.FT_Get_Char_Index.argtypes = [p, ctypes.c_ulong]
        self.ft.FT_Get_Char_Index.restype = ctypes.c_uint
        self.ft.FT_Get_First_Char.argtypes = [p, ctypes.POINTER(ctypes.c_uint)]
        self.ft.FT_Get_First_Char.restype = ctypes.c_ulong
        for name, args, res in (
                ("FcPatternCreate", [], p), ("FcPatternAddString", [p, s, s], i),
                ("FcPatternAddInteger", [p, s, i], i),
                ("FcConfigSubstitute", [p, p, i], i), ("FcDefaultSubstitute", [p], None),
                ("FcFontMatch", [p, p, ctypes.POINTER(i)], p),
                ("FcPatternGetString", [p, s, i, ctypes.POINTER(s)], i),
                ("FcPatternGetInteger", [p, s, i, ctypes.POINTER(i)], i),
                ("FcPatternDestroy", [p], None)):
            fn = getattr(self.fc, name)
            fn.argtypes, fn.restype = args, res
        self.cairo.cairo_ft_font_face_create_for_ft_face.argtypes = [p, i]
        self.cairo.cairo_ft_font_face_create_for_ft_face.restype = p
        self.cairo.cairo_set_font_face.argtypes = [p, p]
        self.lib = p()
        if self.ft.FT_Init_FreeType(ctypes.byref(self.lib)):
            raise OfdError("FreeType 初始化失败")
        self.keep = []       # 字体数据要一直留在内存里
        self.system = {}

    def _wrap(self, face):
        return {"ft": face, "cairo": self.cairo.cairo_ft_font_face_create_for_ft_face(face, 0)}

    def from_bytes(self, data):
        face = ctypes.c_void_p()
        if self.ft.FT_New_Memory_Face(self.lib, data, len(data), 0, ctypes.byref(face)):
            return None
        self.keep.append(data)
        return self._wrap(face)

    def from_system(self, name, bold=False, italic=False):
        key = (name, bold, italic)
        if key in self.system:
            return self.system[key]
        families = [name] if name else []
        low = name.lower()
        for needle, group in self.KEYS:
            if needle in low:
                families += self.ALIASES[group]
                break
        pat = self.fc.FcPatternCreate()
        for f in families:
            self.fc.FcPatternAddString(pat, b"family", f.encode("utf-8"))
        self.fc.FcPatternAddString(pat, b"lang", b"zh-cn")
        self.fc.FcPatternAddInteger(pat, b"weight", 200 if bold else 80)
        self.fc.FcPatternAddInteger(pat, b"slant", 100 if italic else 0)
        self.fc.FcConfigSubstitute(None, pat, 0)
        self.fc.FcDefaultSubstitute(pat)
        res = ctypes.c_int()
        found = self.fc.FcFontMatch(None, pat, ctypes.byref(res))
        font = None
        if found:
            path, index = ctypes.c_char_p(), ctypes.c_int(0)
            if self.fc.FcPatternGetString(found, b"file", 0, ctypes.byref(path)) == 0:
                self.fc.FcPatternGetInteger(found, b"index", 0, ctypes.byref(index))
                face = ctypes.c_void_p()
                if not self.ft.FT_New_Face(self.lib, path.value, index.value & 0xFFFF,
                                           ctypes.byref(face)):
                    font = self._wrap(face)
            self.fc.FcPatternDestroy(found)
        self.fc.FcPatternDestroy(pat)
        self.system[key] = font
        return font

    def glyph(self, font, char):
        code = ord(char)
        g = self.ft.FT_Get_Char_Index(font["ft"], code)
        if not g and code < 0x100:
            g = self.ft.FT_Get_Char_Index(font["ft"], 0xF000 + code)  # 符号字体
        return g

    def use(self, cr, font):
        # PycairoContext 的第一个字段就是 cairo_t*
        ctx = ctypes.c_void_p.from_address(id(cr) + object.__basicsize__)
        self.cairo.cairo_set_font_face(ctx, font["cairo"])


# ---------------------- 电子印章 ----------------------

def der_items(data, start, end):
    """逐个给出 (tag, 内容起点, 内容终点)."""
    pos = start
    while pos + 2 <= end:
        t, size = data[pos], data[pos + 1]
        pos += 2
        if size & 0x80:
            n = size & 0x7F
            if n == 0 or n > 4 or pos + n > end:
                return
            size = int.from_bytes(data[pos:pos + n], "big")
            pos += n
        if pos + size > end:
            return
        yield t, pos, pos + size
        pos += size


def seal_picture(data):
    """
    从签章数据 (GB/T 38540 / GM/T 0031) 里找印章图案, 返回 (类型, 字节) 或 None.
    图案的结构是 SEQUENCE { IA5String 类型, OCTET STRING 数据, INTEGER 宽, INTEGER 高 }.
    """
    stack = [(0, len(data), 0)]
    while stack:
        start, end, depth = stack.pop()
        items = list(der_items(data, start, end))
        kinds = [t for t, _, _ in items[:4]]
        if len(kinds) == 4 and kinds[0] in (0x16, 0x0C, 0x13) and kinds[1:] == [0x04, 0x02, 0x02]:
            kind = data[items[0][1]:items[0][2]].decode("ascii", "replace").strip().lower().lstrip(".")
            return kind, data[items[1][1]:items[1][2]]
        if depth < 12:
            for t, s, e in reversed(items):
                if t & 0x20 or t == 0x04:
                    stack.append((s, e, depth + 1))
    return None


# ---------------------- JBIG2 图片 ----------------------

def jbig2_to_pixbuf(data):
    """GdkPixbuf 不认识 JBIG2, 套一层 PDF 让 Poppler 解码. 只支持顺序存放的文件."""
    import cairo
    import gi
    gi.require_version("Poppler", "0.18")
    gi.require_version("Gdk", "3.0")
    from gi.repository import Gdk, Gio, GLib, Poppler
    if not data.startswith(b"\x97JB2\r\n\x1a\n") or len(data) < 40 or not data[8] & 1:
        raise OfdError("图片格式不支持")
    body = data[9 if data[8] & 2 else 13:]
    # 找页面信息段 (类型 48), 里面有宽和高. 段头: 号(4) 标志(1) 引用数(1) 页号(1) 长度(4)
    pos = 0
    size = None
    while pos + 11 <= len(body) and size is None:
        flags, refs = body[pos + 4], body[pos + 5] >> 5
        number = int.from_bytes(body[pos:pos + 4], "big")
        if refs == 7:
            break
        ref_size = 1 if number <= 256 else 2 if number <= 65536 else 4
        head = pos + 6 + refs * ref_size + (4 if flags & 0x40 else 1)
        length = int.from_bytes(body[head:head + 4], "big")
        if flags & 0x3F == 48:
            size = (int.from_bytes(body[head + 4:head + 8], "big"),
                    int.from_bytes(body[head + 8:head + 12], "big"))
        pos = head + 4 + length
    if not size or not 0 < size[0] <= 20000 or not 0 < size[1] <= 20000:
        raise OfdError("图片格式不支持")
    w, h = size
    content = b"%d 0 0 %d 0 0 cm /I Do" % (w, h)
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 %d %d]/Contents 4 0 R"
        b"/Resources<</XObject<</I 5 0 R>>>>>>" % (w, h),
        b"<</Length %d>>stream\n%s\nendstream" % (len(content), content),
        b"<</Type/XObject/Subtype/Image/Width %d/Height %d/ColorSpace/DeviceGray/BitsPerComponent 1"
        b"/Filter/JBIG2Decode/Length %d>>stream\n%s\nendstream" % (w, h, len(body), body),
    ]
    pdf, offsets = b"%PDF-1.4\n", []
    for i, obj in enumerate(objects):
        offsets.append(len(pdf))
        pdf += b"%d 0 obj%s endobj\n" % (i + 1, obj)
    xref = len(pdf)
    pdf += b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    pdf += b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % xref
    try:
        stream = Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(pdf))
        page = Poppler.Document.new_from_stream(stream, len(pdf), None, None).get_page(0)
    except GLib.Error as e:
        raise OfdError("图片格式不支持") from e
    surface = cairo.ImageSurface(cairo.FORMAT_RGB24, w, h)
    cr = cairo.Context(surface)
    cr.set_source_rgb(1, 1, 1)
    cr.paint()
    page.render(cr)
    return Gdk.pixbuf_get_from_surface(surface, 0, 0, w, h)


# ---------------------- 渲染 ----------------------

class Resources:
    def __init__(self):
        self.fonts, self.images, self.params = {}, {}, {}
        self.spaces, self.composites = {}, {}


class Renderer:
    def __init__(self, fonts, depth=0, warned=None):
        self.fonts = fonts
        self.depth = depth
        self.surfaces = {}
        self.warned = [] if warned is None else warned
        self.missing = set()    # 哪个字体里都没有的字

    def warn(self, msg):
        if msg not in self.warned:
            self.warned.append(msg)
            warn(msg)

    # ---- 打开 ----

    def open(self, data):
        self.pkg = Package(data)
        root_path = self.pkg.find("", "OFD.xml")
        if not root_path:
            raise OfdError("文件损坏或不是有效的 OFD")
        self.pages = []
        for body in children(self.pkg.xml(root_path), "DocBody"):
            loc = self.pkg.find("", text_of(body, "DocRoot"))
            if loc:
                self._open_doc(loc, self.pkg.find("", text_of(body, "Signatures")))
        if not self.pages:
            raise OfdError("没有页面")

    def _open_doc(self, path, sig_path):
        doc, base = self.pkg.xml(path), posixpath.dirname(path)
        common = child(doc, "CommonData")
        res = Resources()
        if common is not None:
            for el in common:
                if tag(el) in ("PublicRes", "DocumentRes"):
                    self._load_res(self.pkg.find(base, text_of(el)), res)
        templates = {t.get("ID"): self.pkg.find(base, t.get("BaseLoc"))
                     for t in children(common, "TemplatePage")}
        area = child(common, "PageArea")
        by_id = {}
        for p in children(child(doc, "Pages"), "Page"):
            loc = self.pkg.find(base, p.get("BaseLoc"))
            if not loc:
                raise OfdError("缺少页面内容")
            page = {"path": loc, "res": res, "templates": templates, "area": area,
                    "annots": [], "stamps": []}
            by_id[p.get("ID")] = page
            self.pages.append(page)
        annots = self.pkg.find(base, text_of(doc, "Annotations"))
        if annots:
            for p in children(self.pkg.xml(annots), "Page"):
                loc = self.pkg.find(posixpath.dirname(annots), text_of(p, "FileLoc"))
                if loc and p.get("PageID") in by_id:
                    by_id[p.get("PageID")]["annots"].append(loc)
        if sig_path:
            try:
                self._load_stamps(sig_path, by_id)
            except OfdError as e:
                self.warn(f"印章读不出来: {e}")

    def _load_stamps(self, path, by_id):
        for s in children(self.pkg.xml(path), "Signature"):
            loc = self.pkg.find(posixpath.dirname(path), s.get("BaseLoc"))
            if not loc:
                continue
            root, base = self.pkg.xml(loc), posixpath.dirname(loc)
            info = child(root, "SignedInfo")
            marks = children(info, "StampAnnot")
            if not marks:
                continue
            value = self.pkg.find(base, text_of(root, "SignedValue"))
            pic = seal_picture(self.pkg.read(value)) if value else None
            if not pic:
                seal = self.pkg.find(base, text_of(child(info, "Seal"), "BaseLoc"))
                pic = seal_picture(self.pkg.read(seal)) if seal else None
            if not pic:
                self.warn("有一个印章取不到图案, 没有画出来")
                continue
            for m in marks:
                box = box_of(m.get("Boundary"))
                page = by_id.get(m.get("PageRef"))
                if box and page:
                    page["stamps"].append((pic, box, box_of(m.get("Clip"))))

    def _load_res(self, path, res):
        if not path:
            return
        root = self.pkg.xml(path)
        base = posixpath.dirname(path)
        media = posixpath.normpath(posixpath.join(base, (root.get("BaseLoc") or "").lstrip("/")))
        if (root.get("BaseLoc") or "").startswith("/"):
            media = posixpath.normpath(root.get("BaseLoc")).lstrip("/")

        def locate(loc):
            return self.pkg.find(media, loc) or self.pkg.find(base, loc)

        for group in root:
            for el in group:
                kind, key = tag(el), el.get("ID")
                if kind == "ColorSpace":
                    res.spaces[key] = el
                elif kind == "DrawParam":
                    res.params[key] = el
                elif kind == "Font":
                    res.fonts[key] = {"el": el, "file": locate(text_of(el, "FontFile")), "font": None}
                elif kind == "MultiMedia":
                    res.images[key] = locate(text_of(el, "MediaFile"))
                elif kind == "CompositeGraphicUnit":
                    res.composites[key] = el

    # ---- 页面 ----

    def page_box(self, page, root=None):
        root = root if root is not None else self.pkg.xml(page["path"])
        for area in (child(root, "Area"), page["area"]):
            box = box_of(text_of(area, "PhysicalBox"))
            if box and box[2] > 0 and box[3] > 0:
                return box
        return [0, 0, 210, 297]

    def draw_page(self, cr, page, root=None):
        """单位是毫米, 左上角为原点."""
        root = root if root is not None else self.pkg.xml(page["path"])
        x, y, w, h = self.page_box(page, root)
        res = page["res"]
        extra = children(root, "PageRes")
        if extra:
            res = Resources()
            for k, v in vars(page["res"]).items():
                getattr(res, k).update(v)
            for el in extra:
                self._load_res(self.pkg.find(posixpath.dirname(page["path"]), text_of(el)), res)
        cr.save()
        cr.translate(-x, -y)
        cr.rectangle(x, y, w, h)
        cr.clip()

        order = {"Background": 0, "Body": 1, "Foreground": 2}
        layers = []
        for t in children(root, "Template"):
            loc = page["templates"].get(t.get("TemplateID"))
            if not loc:
                self.warn("缺少模板页")
                continue
            z = order.get(t.get("ZOrder"), 0)
            troot = self.pkg.xml(loc)
            for layer in children(child(troot, "Content"), "Layer"):
                layers.append((z, layer))
        for layer in children(child(root, "Content"), "Layer"):
            layers.append((order.get(layer.get("Type"), 1), layer))
        for _, layer in sorted(layers, key=lambda v: v[0]):
            style = self._param(res, layer.get("DrawParam"))
            self._draw_children(cr, layer, res, style, 1.0)

        for loc in page["annots"]:
            for a in children(self.pkg.xml(loc), "Annot"):
                if not flag(a, "Visible", True) or not flag(a, "Print", True):
                    continue
                ap = child(a, "Appearance")
                if ap is None:
                    continue
                box = box_of(ap.get("Boundary")) or [0, 0, 0, 0]
                cr.save()
                cr.translate(box[0], box[1])
                self._draw_children(cr, ap, res, self._param(res, ap.get("DrawParam")), 1.0)
                cr.restore()
        for pic, box, clip in page["stamps"]:
            self._draw_seal(cr, pic, box, clip)
        cr.restore()

    def _draw_seal(self, cr, pic, box, clip):
        kind, data = pic
        cr.save()
        cr.translate(box[0], box[1])
        if clip:
            cr.rectangle(*clip)
            cr.clip()
        try:
            if kind == "ofd" or data[:2] == b"PK":
                if self.depth >= 2:
                    return
                sub = Renderer(self.fonts, self.depth + 1, self.warned)
                sub.missing = self.missing
                sub.open(io.BytesIO(data))
                _, _, w, h = sub.page_box(sub.pages[0])
                cr.scale(box[2] / w, box[3] / h)
                sub.draw_page(cr, sub.pages[0])
            else:
                self._paint_image(cr, self._load_image(data, white_is_clear=True), box[2], box[3], 1.0)
        except OfdError as e:
            self.warn(f"有一个印章没有画出来: {e}")
        finally:
            cr.restore()

    # ---- 图元 ----

    def _param(self, res, key, seen=()):
        """绘制参数, 展开 Relative 继承. 返回 {属性名: 值, "FillColor": 元素, ...}"""
        el = res.params.get(key)
        if el is None or key in seen:
            return {}
        style = self._param(res, el.get("Relative"), seen + (key,))
        return self._own_style(style, el)

    def _own_style(self, base, el):
        style = dict(base)
        for k in ("LineWidth", "Join", "Cap", "DashOffset", "DashPattern", "MiterLimit"):
            if el.get(k) is not None:
                style[k] = el.get(k)
        for c in el:
            if tag(c) in ("FillColor", "StrokeColor"):
                style[tag(c)] = c
        return style

    def _draw_children(self, cr, parent, res, style, alpha, depth=0):
        if depth > MAX_DEPTH:
            return
        handlers = {"PathObject": self._draw_path, "TextObject": self._draw_text,
                    "ImageObject": self._draw_image}
        for el in parent:
            kind = tag(el)
            if kind == "PageBlock":
                self._draw_children(cr, el, res, style, alpha, depth + 1)
                continue
            if kind not in handlers and kind != "CompositeObject":
                continue
            if not flag(el, "Visible", True):
                continue
            own = dict(style)
            if el.get("DrawParam"):
                own.update(self._param(res, el.get("DrawParam")))
            own = self._own_style(own, el)
            a = alpha * min(max(num(el, "Alpha", 255) / 255, 0), 1)
            box = box_of(el.get("Boundary")) or [0, 0, 0, 0]
            ctm = floats(el.get("CTM"))
            ctm = ctm if len(ctm) == 6 and abs(ctm[0] * ctm[3] - ctm[1] * ctm[2]) > 1e-12 else None
            cr.save()
            try:
                cr.translate(box[0], box[1])
                self._clip(cr, el, ctm)
                if ctm:
                    self._transform(cr, ctm)
                if kind == "CompositeObject":
                    unit = res.composites.get(el.get("ResourceID"))
                    content = child(unit, "Content")
                    if content is not None:
                        self._draw_children(cr, content, res, own, a, depth + 1)
                else:
                    handlers[kind](cr, el, res, own, a, box, ctm)
            finally:
                cr.restore()

    @staticmethod
    def _transform(cr, m):
        import cairo
        cr.transform(cairo.Matrix(*m))

    def _clip(self, cr, el, ctm):
        """一个 Clip 里的多个 Area 取并集, 多个 Clip 之间取交集. 文字裁剪区很少见, 忽略."""
        clips = child(el, "Clips")
        if clips is None:
            return
        for clip in children(clips, "Clip"):
            cr.new_path()
            drawn = False
            rule = 0
            for area in children(clip, "Area"):
                p = child(area, "Path")
                if p is None:
                    continue
                cr.save()
                if ctm and flag(clips, "TransFlag", True):
                    self._transform(cr, ctm)
                m = floats(area.get("CTM"))
                if len(m) == 6:
                    self._transform(cr, m)
                b = box_of(p.get("Boundary"))
                if b:
                    cr.translate(b[0], b[1])
                pm = floats(p.get("CTM"))
                if len(pm) == 6:
                    self._transform(cr, pm)
                self._trace(cr, text_of(p, "AbbreviatedData"))
                cr.restore()
                drawn = True
                rule = 1 if p.get("Rule") == "Even-Odd" else 0
            if drawn:
                cr.set_fill_rule(rule)
                cr.clip()
                cr.set_fill_rule(0)

    def _color(self, res, el, default):
        """返回 (r, g, b, a), 或 None 表示不画."""
        if el is None:
            return default
        a = min(max(num(el, "Alpha", 255) / 255, 0), 1)
        space = res.spaces.get(el.get("ColorSpace"))
        kind = (space.get("Type") if space is not None else "RGB") or "RGB"
        bits = int(num(space, "BitsPerComponent", 8)) if space is not None else 8
        value = el.get("Value")
        if value is None and el.get("Index") is not None and space is not None:
            entries = children(child(space, "Palette"), "CV")
            i = int(num(el, "Index", 0))
            value = text_of(entries[i]) if 0 <= i < len(entries) else None
        if value is None:
            return default[:3] + (a,) if default else None
        v = []
        for t in value.replace(",", " ").split():
            try:
                v.append(int(t[1:], 16) if t.startswith("#") else float(t))
            except ValueError:
                v.append(0)
        v = [min(max(c / ((1 << bits) - 1), 0), 1) for c in v]
        if kind.upper() == "CMYK" or len(v) == 4:
            v += [0] * (4 - len(v))
            return tuple((1 - c) * (1 - v[3]) for c in v[:3]) + (a,)
        if kind.upper() == "GRAY" or len(v) < 3:
            g = v[0] if v else 0
            return (g, g, g, a)
        return tuple(v[:3]) + (a,)

    def _set_source(self, cr, res, el, default, alpha, box):
        """设好画笔. 返回 False 表示这部分已处理完或不用画."""
        import cairo
        grad = next((c for c in el if tag(c) in ("AxialShd", "RadialShd", "GouraudShd",
                                                 "LaGourandShd", "LaGouraudShd")), None) \
            if el is not None else None
        if grad is None:
            c = self._color(res, el, default)
            if c is None:
                return False
            cr.set_source_rgba(c[0], c[1], c[2], c[3] * alpha)
            return True

        stops = []
        segs = children(grad, "Segment")
        for i, s in enumerate(segs):
            c = self._color(res, child(s, "Color"), (0, 0, 0, 1))
            stops.append((num(s, "Position", i / max(len(segs) - 1, 1)), c))
        start, end = floats(grad.get("StartPoint")), floats(grad.get("EndPoint"))
        if tag(grad) not in ("AxialShd", "RadialShd") or not stops or len(start) != 2 or len(end) != 2:
            self.warn("有一种渐变不支持, 用纯色代替")
            c = self._color(res, next((e for e in grad.iter() if tag(e) == "Color"), None),
                            (0.5, 0.5, 0.5, 1))
            cr.set_source_rgba(c[0], c[1], c[2], c[3] * alpha)
            return True
        if tag(grad) == "AxialShd":
            pat = cairo.LinearGradient(start[0], start[1], end[0], end[1])
        else:
            pat = cairo.RadialGradient(start[0], start[1], num(grad, "StartRadius", 0),
                                       end[0], end[1], num(grad, "EndRadius", 0))
        for pos, c in stops:
            pat.add_color_stop_rgba(min(max(pos, 0), 1), c[0], c[1], c[2], c[3] * alpha)
        kind = grad.get("MapType", "Direct")
        if kind == "Repeat":
            pat.set_extend(cairo.EXTEND_REPEAT)
        elif kind == "Reflect":
            pat.set_extend(cairo.EXTEND_REFLECT)
        else:
            pat.set_extend(cairo.EXTEND_PAD if num(grad, "Extend", 0) else cairo.EXTEND_NONE)
        cr.set_source(pat)
        return True

    def _tile(self, cr, res, pattern, alpha, box, depth=0):
        """底纹: 在当前裁剪区里平铺 CellContent."""
        cell = child(pattern, "CellContent")
        w, h = num(pattern, "Width", 0), num(pattern, "Height", 0)
        if cell is None or w <= 0 or h <= 0:
            return
        sx, sy = max(num(pattern, "XStep", w), w), max(num(pattern, "YStep", h), h)
        cr.save()
        m = floats(pattern.get("CTM"))
        if len(m) == 6 and abs(m[0] * m[3] - m[1] * m[2]) > 1e-12:
            self._transform(cr, m)
        x1, y1, x2, y2 = cr.clip_extents()
        i1, i2 = math.floor((x1 - w) / sx), math.ceil(x2 / sx)
        j1, j2 = math.floor((y1 - h) / sy), math.ceil(y2 / sy)
        if (i2 - i1 + 1) * (j2 - j1 + 1) > 20000:
            self.warn("底纹太密, 没有画出来")
        else:
            for j in range(j1, j2 + 1):
                for i in range(i1, i2 + 1):
                    cr.save()
                    cr.translate(i * sx, j * sy)
                    cr.rectangle(0, 0, w, h)
                    cr.clip()
                    self._draw_children(cr, cell, res, {}, alpha, depth + 1)
                    cr.restore()
        cr.restore()

    @staticmethod
    def _trace(cr, data):
        t = re.findall(r"[A-Za-z]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", data or "")
        need = {"M": 2, "S": 2, "L": 2, "Q": 4, "B": 6, "A": 7, "C": 0}
        i, op, x, y = 0, None, 0.0, 0.0
        while i < len(t):
            if t[i].isalpha():
                op = t[i].upper()
                i += 1
            n = need.get(op)
            if n is None:
                i += 1
                continue
            if n == 0:
                cr.close_path()
                if cr.has_current_point():
                    x, y = cr.get_current_point()
                op = None
                continue
            args = t[i:i + n]
            if len(args) < n or any(a.isalpha() for a in args):
                op = None
                i += 1
                continue
            v = [float(a) for a in args]
            i += n
            if op in "MS":
                cr.move_to(*v)
                op = "L" if op == "M" else op
            elif op == "L":
                cr.line_to(*v)
            elif op == "Q":
                cr.curve_to(x + (v[0] - x) * 2 / 3, y + (v[1] - y) * 2 / 3,
                            v[2] + (v[0] - v[2]) * 2 / 3, v[3] + (v[1] - v[3]) * 2 / 3, v[2], v[3])
            elif op == "B":
                cr.curve_to(*v)
            elif op == "A":
                Renderer._arc(cr, x, y, *v)
            x, y = v[-2:]

    @staticmethod
    def _arc(cr, x1, y1, rx, ry, angle, large, sweep, x2, y2):
        """SVG 式的端点椭圆弧."""
        import cairo
        rx, ry = abs(rx), abs(ry)
        if rx < 1e-9 or ry < 1e-9 or (x1 == x2 and y1 == y2):
            cr.line_to(x2, y2)
            return
        phi = math.radians(angle)
        cos, sin = math.cos(phi), math.sin(phi)
        dx, dy = (x1 - x2) / 2, (y1 - y2) / 2
        px, py = cos * dx + sin * dy, -sin * dx + cos * dy
        k = px * px / (rx * rx) + py * py / (ry * ry)
        if k > 1:
            rx, ry = rx * math.sqrt(k), ry * math.sqrt(k)
        q = rx * rx * py * py + ry * ry * px * px
        f = math.sqrt(max(rx * rx * ry * ry - q, 0) / q) if q else 0
        if bool(large) == bool(sweep):
            f = -f
        cx, cy = f * rx * py / ry, -f * ry * px / rx
        a1 = math.atan2((py - cy) / ry, (px - cx) / rx)
        a2 = math.atan2((-py - cy) / ry, (-px - cx) / rx)
        saved = cr.get_matrix()
        cr.transform(cairo.Matrix(cos, sin, -sin, cos, cos * cx - sin * cy + (x1 + x2) / 2,
                                  sin * cx + cos * cy + (y1 + y2) / 2))
        cr.scale(rx, ry)
        (cr.arc if sweep else cr.arc_negative)(0, 0, 1, a1, a2)
        cr.set_matrix(saved)

    def _line_style(self, cr, style, default_width=0.353):
        import cairo

        def f(name, default):
            v = floats(style.get(name))
            return v[0] if v else default

        cr.set_line_width(max(f("LineWidth", default_width), 0.01))
        cr.set_line_cap({"Round": cairo.LINE_CAP_ROUND, "Square": cairo.LINE_CAP_SQUARE}
                        .get(style.get("Cap"), cairo.LINE_CAP_BUTT))
        cr.set_line_join({"Round": cairo.LINE_JOIN_ROUND, "Bevel": cairo.LINE_JOIN_BEVEL}
                         .get(style.get("Join"), cairo.LINE_JOIN_MITER))
        cr.set_miter_limit(max(f("MiterLimit", 4.234), 1))
        dash = [abs(d) for d in floats(style.get("DashPattern"))]
        cr.set_dash(dash if sum(dash) > 0 else [], f("DashOffset", 0))

    def _fill_and_stroke(self, cr, res, style, alpha, box, fill, stroke):
        """当前路径已经画好."""
        black = (0, 0, 0, 1)
        path = cr.copy_path()
        for on, name in ((fill, "FillColor"), (stroke, "StrokeColor")):
            if not on:
                continue
            color = style.get(name)
            pattern = child(color, "Pattern")
            cr.new_path()
            cr.append_path(path)
            if pattern is not None and name == "FillColor":
                cr.save()
                cr.clip()
                self._tile(cr, res, pattern, alpha, box)
                cr.restore()
            elif self._set_source(cr, res, color, black if name == "StrokeColor" else
                                  (black if fill == "text" else None), alpha, box):
                cr.fill() if name == "FillColor" else cr.stroke()
        cr.new_path()

    def _draw_path(self, cr, el, res, style, alpha, box, ctm):
        cr.new_path()
        self._trace(cr, text_of(el, "AbbreviatedData"))
        self._line_style(cr, style)
        cr.set_fill_rule(1 if el.get("Rule") == "Even-Odd" else 0)
        self._fill_and_stroke(cr, res, style, alpha, box,
                              flag(el, "Fill", False), flag(el, "Stroke", True))

    # ---- 图片 ----

    def _load_image(self, data, white_is_clear=False):
        import gi
        gi.require_version("GdkPixbuf", "2.0")
        gi.require_version("Gdk", "3.0")
        from gi.repository import GdkPixbuf, GLib
        if data.startswith(b"\x97JB2"):
            return jbig2_to_pixbuf(data)
        loader = GdkPixbuf.PixbufLoader()
        try:
            loader.write(data)
            loader.close()
        except GLib.Error as e:
            try:
                loader.close()
            except GLib.Error:
                pass
            raise OfdError("图片格式不支持") from e
        pix = loader.get_pixbuf()
        if pix is None:
            raise OfdError("图片格式不支持")
        if white_is_clear and not pix.get_has_alpha():
            pix = pix.add_alpha(True, 255, 255, 255)
        return pix

    @staticmethod
    def _paint_image(cr, pix, w, h, alpha):
        import cairo
        from gi.repository import Gdk
        cr.save()
        cr.scale(w / pix.get_width(), h / pix.get_height())
        Gdk.cairo_set_source_pixbuf(cr, pix, 0, 0)
        cr.get_source().set_extend(cairo.EXTEND_PAD)
        cr.rectangle(0, 0, pix.get_width(), pix.get_height())
        cr.clip()
        cr.paint_with_alpha(alpha)
        cr.restore()

    def _draw_image(self, cr, el, res, style, alpha, box, ctm):
        path = res.images.get(el.get("ResourceID"))
        if not path:
            self.warn("有一张图片在文件里找不到")
            return
        if path not in self.surfaces:
            try:
                self.surfaces[path] = self._load_image(self.pkg.read(path))
            except OfdError as e:
                raise OfdError(f"有图片打不开 ({posixpath.basename(path)}): {e}") from e
        if not ctm:
            cr.scale(box[2], box[3])
        self._paint_image(cr, self.surfaces[path], 1, 1, alpha)

    # ---- 文字 ----

    def _font(self, res, key):
        """返回 (字体, 是否内嵌, 是否需要加粗, 是否需要倾斜)."""
        entry = res.fonts.get(key)
        if entry is None:
            return self.fonts.from_system("宋体"), False
        if entry["font"] is None:
            el, font, embedded = entry["el"], None, False
            if entry["file"]:
                font = self.fonts.from_bytes(self.pkg.read(entry["file"]))
                embedded = font is not None
                if not embedded:
                    self.warn("有内嵌字体打不开, 用系统字体代替")
            if font is None:
                name = el.get("FontName") or el.get("FamilyName") or ""
                font = self.fonts.from_system(name, flag(el, "Bold", False) or "bold" in name.lower(),
                                              flag(el, "Italic", False))
            entry["font"] = (font, embedded)
        return entry["font"]

    @staticmethod
    def _deltas(s):
        """展开 "g 重复次数 值" 的简写."""
        out, t, i = [], (s or "").replace(",", " ").split(), 0
        while i < len(t):
            try:
                if t[i].lower() == "g" and i + 2 < len(t):
                    out += [float(t[i + 2])] * min(int(float(t[i + 1])), 100000)
                    i += 3
                    continue
                out.append(float(t[i]))
            except ValueError:
                pass
            i += 1
        return out

    def _draw_text(self, cr, el, res, style, alpha, box, ctm):
        import cairo
        size = num(el, "Size", 0)
        font, embedded = self._font(res, el.get("Font"))
        if size <= 0:
            return
        if font is None:
            raise OfdError("系统里没有可用的中文字体")
        # 指定字形号只对内嵌字体有意义: 系统里同名字体的字形编号不一定一样
        mapping, skip = {}, set()
        if embedded:
            for t in children(el, "CGTransform"):
                pos = int(num(t, "CodePosition", 0))
                count = int(num(t, "CodeCount", 1))
                mapping[pos] = [int(g) for g in floats(text_of(t, "Glyphs"))]
                skip.update(range(pos + 1, pos + count))
                if len(mapping[pos]) == count:  # 一一对应, 拆开好对位置
                    ids = mapping.pop(pos)
                    skip.difference_update(range(pos + 1, pos + count))
                    mapping.update({pos + k: [g] for k, g in enumerate(ids)})

        hscale = num(el, "HScale", 1) or 1
        char_dir = math.radians(num(el, "CharDirection", 0))
        read_dir = int(num(el, "ReadDirection", 0)) % 360
        italic = flag(el, "Italic", False)
        bold = num(el, "Weight", 400) >= 600
        runs = []   # [(字体, 字形号, x, y)]
        code, x, y = 0, 0.0, 0.0
        for tc in children(el, "TextCode"):
            x, y = num(tc, "X", x), num(tc, "Y", y)
            dx, dy = self._deltas(tc.get("DeltaX")), self._deltas(tc.get("DeltaY"))
            chars = tc.text or ""
            if not dx and not dy and len(chars) > 1:
                chars = chars.strip("\r\n")
            cx, cy = x, y
            for i, ch in enumerate(chars):
                if code in mapping:
                    adv = 0.0
                    for g in mapping[code]:
                        runs.append((font, g, cx + adv, cy))
                        adv += self._advance(cr, font, g, size) if len(mapping[code]) > 1 else 0
                elif code not in skip and ch not in "\r\n\t \u00a0\u3000":
                    use, g = font, self.fonts.glyph(font, ch)
                    if not g:
                        use = self.fonts.from_system("宋体") or font
                        g = self.fonts.glyph(use, ch)
                        if not g:
                            use = self.fonts.from_system("") or font
                            g = self.fonts.glyph(use, ch)
                        if not g:
                            self.missing.add(ch)
                    runs.append((use, g, cx, cy))
                if i < len(chars) - 1:
                    if dx:
                        # 间距写少了的话, 剩下的字沿用最后一个
                        cx += dx[min(i, len(dx) - 1)]
                    elif not dx and not dy:
                        # 没写间距就按字宽排
                        g = self.fonts.glyph(font, ch)
                        step = self._advance(cr, font, g, size) * hscale
                        cx += step * {0: 1, 180: -1}.get(read_dir, 0)
                        cy += step * {90: 1, 270: -1}.get(read_dir, 0)
                    if dy:
                        cy += dy[min(i, len(dy) - 1)]
                code += 1

        cr.new_path()
        for use, g, gx, gy in runs:
            self.fonts.use(cr, use)
            m = cairo.Matrix(size * hscale, 0, -0.2 * size if italic else 0, size, 0, 0)
            if char_dir:
                m = m.multiply(cairo.Matrix.init_rotate(char_dir))
            cr.set_font_matrix(m)
            cr.move_to(gx, gy)
            cr.glyph_path([(g, gx, gy)])
        stroke = flag(el, "Stroke", False)
        self._line_style(cr, style)
        fill = "text" if flag(el, "Fill", True) else False
        cr.set_fill_rule(0)
        if bold and fill and not stroke:
            path = cr.copy_path()
            cr.set_line_width(size * 0.03)
            if self._set_source(cr, res, style.get("FillColor"), (0, 0, 0, 1), alpha, box):
                cr.stroke()
            cr.append_path(path)
        self._fill_and_stroke(cr, res, style, alpha, box, fill, stroke)

    def _advance(self, cr, font, glyph, size):
        import cairo
        self.fonts.use(cr, font)
        # 用大字号量再缩回来, 免得受取整影响
        cr.set_font_matrix(cairo.Matrix(100, 0, 0, 100, 0, 0))
        return cr.glyph_extents([(glyph, 0, 0)])[4] * size / 100


def convert(in_path, out_path):
    """转换并返回没能完整画出来的地方 (说明文字 list). 文件有问题时抛 OfdError."""
    import cairo
    import gi
    gi.require_foreign("cairo")
    renderer = Renderer(Fonts())
    renderer.open(in_path)
    surface = cairo.PDFSurface(out_path, 595, 842)
    options = cairo.FontOptions()
    options.set_hint_style(cairo.HINT_STYLE_NONE)
    options.set_hint_metrics(cairo.HINT_METRICS_OFF)
    for page in renderer.pages:
        root = renderer.pkg.xml(page["path"])
        _, _, w, h = renderer.page_box(page, root)
        surface.set_size(w * MM, h * MM)
        cr = cairo.Context(surface)
        cr.set_font_options(options)
        cr.set_tolerance(0.02)
        cr.scale(MM, MM)
        renderer.draw_page(cr, page, root)
        cr.show_page()
    surface.finish()
    if renderer.missing:
        chars = "".join(sorted(renderer.missing))
        renderer.warn(f"系统字体里缺 {len(chars)} 个字: {chars[:10]}{'…' if len(chars) > 10 else ''}")
    return renderer.warned


if __name__ == "__main__":
    print(convert(sys.argv[1], sys.argv[2]))
