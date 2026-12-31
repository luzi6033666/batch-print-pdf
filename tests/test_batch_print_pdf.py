"""python3 -m unittest discover tests   (需要 python3-gi、python3-gi-cairo、gir1.2-poppler-0.18)"""
import importlib.machinery
import importlib.util
import os
import sys
import tempfile
import unittest
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("bpp", os.path.join(ROOT, "batch-print-pdf"))
spec = importlib.util.spec_from_loader("bpp", loader)
bpp = importlib.util.module_from_spec(spec)
loader.exec_module(bpp)
import ofd2pdf  # noqa: E402

NS = 'xmlns:ofd="http://www.ofdspec.org/2016"'


def make_pdf(path, sizes):
    import cairo
    surface = cairo.PDFSurface(path, *sizes[0])
    cr = cairo.Context(surface)
    for w, h in sizes:
        surface.set_size(w, h)
        cr.set_source_rgb(1, 0, 0)
        cr.rectangle(0, 0, w, h)
        cr.fill()
        cr.show_page()
    surface.finish()


def make_ofd(path, body, extra=()):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("OFD.xml", f"<ofd:OFD {NS}><ofd:DocBody><ofd:DocRoot>Doc_0/Document.xml"
                              "</ofd:DocRoot></ofd:DocBody></ofd:OFD>")
        z.writestr("Doc_0/Document.xml", f"<ofd:Document {NS}><ofd:CommonData><ofd:PageArea>"
                   "<ofd:PhysicalBox>0 0 210 140</ofd:PhysicalBox></ofd:PageArea></ofd:CommonData>"
                   '<ofd:Pages><ofd:Page ID="1" BaseLoc="Pages/P0.xml"/></ofd:Pages></ofd:Document>')
        z.writestr("Doc_0/Pages/P0.xml", f"<ofd:Page {NS}><ofd:Content><ofd:Layer>{body}"
                                         "</ofd:Layer></ofd:Content></ofd:Page>")
        for name, data in extra:
            z.writestr(name, data)


def pixel(pdf, page, fx, fy):
    """页面上某个相对位置的颜色 (r, g, b)."""
    import cairo
    p = bpp.open_pdf(pdf).get_page(page)
    w, h = p.get_size()
    img = cairo.ImageSurface(cairo.FORMAT_RGB24, int(w), int(h))
    cr = cairo.Context(img)
    cr.set_source_rgb(1, 1, 1)
    cr.paint()
    p.render(cr)
    img.flush()
    at = int(h * fy) * img.get_stride() + int(w * fx) * 4
    b, g, r = bytes(img.get_data()[at:at + 3])
    return r, g, b


class Positions(unittest.TestCase):
    def test_duplex(self):
        self.assertEqual(bpp.compute_duplex_positions([3, 2, 4]), [3])
        self.assertEqual(bpp.compute_duplex_positions([4, 3, 2]), [7])
        self.assertEqual(bpp.compute_duplex_positions([1]), [])

    def test_backs(self):
        self.assertEqual(bpp.plan_backs(5, [0, 1, 2], True), [1, 3, None])
        self.assertEqual(bpp.plan_backs(5, [0, 1, 2], False), [None, 3, 1])

    def test_blank_list(self):
        self.assertEqual(bpp.parse_position_list(["5，12、3", "0"]), [5, 12, 3, 0])
        for bad in ("abc", "-1"):
            with self.assertRaises(bpp.BadPositions):
                bpp.parse_position_list([bad])


class Layout(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name

    def build(self, sizes, *args):
        files = []
        for i, s in enumerate(sizes):
            files.append(os.path.join(self.dir, f"{i}.pdf"))
            make_pdf(files[-1], s)
        opts, _ = bpp.parse_args(list(args))
        return bpp.build_output(files, opts, self.dir)

    def test_two_per_sheet(self):
        out = self.build([[(600, 400)], [(600, 400)], [(600, 400)]], "--fit", "a4-2up")
        doc = bpp.open_pdf(out)
        self.assertEqual(doc.get_n_pages(), 2)
        self.assertEqual(tuple(round(v) for v in doc.get_page(0).get_size()), (595, 842))
        self.assertEqual(pixel(out, 0, .5, .25), (255, 0, 0))
        self.assertEqual(pixel(out, 0, .5, .75), (255, 0, 0))
        self.assertEqual(pixel(out, 1, .5, .75), (255, 255, 255))

    def test_four_per_sheet(self):
        out = self.build([[(600, 400)]] * 6, "--fit", "a4-4up")
        doc = bpp.open_pdf(out)
        self.assertEqual(doc.get_n_pages(), 2)
        self.assertEqual(tuple(round(v) for v in doc.get_page(0).get_size()), (842, 595))
        for x in (.25, .75):
            for y in (.25, .75):
                self.assertEqual(pixel(out, 0, x, y), (255, 0, 0))
        self.assertEqual(pixel(out, 0, .005, .25), (255, 255, 255))
        self.assertEqual(pixel(out, 1, .75, .25), (255, 0, 0))
        self.assertEqual(pixel(out, 1, .25, .75), (255, 255, 255))

    def test_gray(self):
        for extra in ([], ["--as-image"]):
            r, g, b = pixel(self.build([[(400, 600)]], "--fit", "a4-portrait", "--gray", *extra), 0, .5, .5)
            self.assertTrue(r == g == b and 40 < r < 120, (r, g, b))

    def test_duplex_padding(self):
        out = self.build([[(400, 600)], [(400, 600)]], "--fit", "a4-portrait", "--duplex")
        self.assertEqual(bpp.count_pages(out), 3)
        self.assertEqual(pixel(out, 1, .5, .5), (255, 255, 255))


class Images(unittest.TestCase):
    def test_jpeg_and_png(self):
        import gi
        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf
        pix = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 3000, 1000)
        pix.fill(0x00FF00FF)
        with tempfile.TemporaryDirectory() as tmp:
            for kind in ("jpeg", "png"):
                src, out = os.path.join(tmp, "a." + kind), os.path.join(tmp, kind + ".pdf")
                pix.savev(src, kind, [], [])
                bpp.image_to_pdf(src, out)
                w, h = bpp.open_pdf(out).get_page(0).get_size()
                self.assertAlmostEqual(w, 842, delta=1)
                self.assertAlmostEqual(w / h, 3, delta=.02)
                r, g, b = pixel(out, 0, .5, .5)
                self.assertTrue(g > 240 and r < 15 and b < 15, (kind, r, g, b))
                with open(out, "rb") as f:
                    self.assertEqual(b"/DCTDecode" in f.read(), kind == "jpeg")


class Ofd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.src = os.path.join(self.tmp.name, "a.ofd")
        self.out = os.path.join(self.tmp.name, "a.pdf")

    def test_path(self):
        make_ofd(self.src, '<ofd:PathObject ID="2" Boundary="0 0 105 140" Fill="true" Stroke="false">'
                           '<ofd:FillColor Value="0 0 255"/><ofd:AbbreviatedData>M 0 0 L 105 0 L 105 140 '
                           "L 0 140 C</ofd:AbbreviatedData></ofd:PathObject>")
        self.assertEqual(ofd2pdf.convert(self.src, self.out), [])
        self.assertEqual(pixel(self.out, 0, .25, .5), (0, 0, 255))
        self.assertEqual(pixel(self.out, 0, .75, .5), (255, 255, 255))

    def test_missing_image_is_reported(self):
        make_ofd(self.src, '<ofd:ImageObject ID="2" Boundary="0 0 10 10" ResourceID="9"/>')
        self.assertTrue(ofd2pdf.convert(self.src, self.out))

    def test_bad_files(self):
        with open(self.src, "wb") as f:
            f.write(b"not a zip")
        with self.assertRaises(ofd2pdf.OfdError):
            ofd2pdf.convert(self.src, self.out)
        make_ofd(self.src, "", [("Encryptions.xml", "<a/>")])
        with self.assertRaises(ofd2pdf.OfdError):
            ofd2pdf.convert(self.src, self.out)

    def test_deltas(self):
        self.assertEqual(ofd2pdf.Renderer._deltas("g 3 2.5 1"), [2.5, 2.5, 2.5, 1.0])


if __name__ == "__main__":
    unittest.main()
