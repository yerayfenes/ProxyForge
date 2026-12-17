"""Black frame regression tests, calibrated against the two supplied test PDFs."""
import re
from PIL import Image, ImageDraw
import pytest
from mocks import FakeStrategy
from src.exporter import Exporter, _mm_to_pt, _source_bleed_mm
from src.models import DeckCard, ResolvedCard
from src.padding import analyze_padding, measure_padding
from src.pdf import PdfWriter

# Measured dark edge runs (left, top, right, bottom) on 420px analysis
# copies of embedded source images; reproduce geometry, not copyrighted art.
@pytest.mark.parametrize("name,size,edges,bleed,expected", [
    ("Hare Apparent",(420,585),(37,42,36,42),0,True),
    ("Delney",(420,585),(37,42,36,42),0,True),
    ("Thrumming Stone",(420,585),(36,42,36,41),0,True),
    ("Plains",(417,590),(38,49,38,49),0,True),
    ("Proxy back",(420,588),(37,45,37,47),0,True),
    ("Eiganjo",(420,573),(36,37,35,38),2.81,False),
    ("Anointed Procession",(420,573),(32,33,32,35),2.81,False),
    ("Mistveil Plains",(420,572),(34,34,34,37),3.04,False),
    ("Abandoned Air Temple",(420,571),(32,33,32,33),3.27,False),
    ("Ojer Taq",(420,587),(14,12,13,20),0,False),
    ("Temple of Civilization",(420,587),(17,17,16,20),0,False),
    ("Akroma's Will",(420,573),(0,0,0,0),2.81,False),
    ("Flowering of the White Tree",(420,571),(0,0,0,34),3.27,False),
])
def test_measured_source_profiles(name,size,edges,bleed,expected):
    w,h=size
    l,t,r,b=edges
    image=Image.new("RGB",size,"black")
    ImageDraw.Draw(image).rectangle((l,t,w-r-1,h-b-1),fill=(160,120,90))
    result=measure_padding(image,bleed)
    assert (result.zoom>1)==expected, name
    assert 1<=result.zoom<=1.15
    if expected:
        # The retained dark frame must not be cropped into artwork.
        for border,trim in zip(result.borders_mm,(63,88,63,88)):
            remaining=trim/2+(border-trim/2)*result.zoom
            assert remaining>=2.4-0.01


def test_unusual_dark_images_not_aggressively_cropped():
    assert measure_padding(Image.new("RGB",(420,587),"black")).zoom==1
    im=Image.new("RGB",(420,587),"black")
    ImageDraw.Draw(im).rectangle((45,45,410,540),fill="orange")
    assert measure_padding(im).zoom==1


def test_export_preserves_trim_and_embedded_pixels(tmp_path):
    im=Image.new("RGB",(630,880),"black")
    ImageDraw.Draw(im).rectangle((55,65,574,814),fill="orange")
    path=tmp_path/"padded.png";im.save(path)
    original=path.read_bytes()
    exporter=Exporter(FakeStrategy(),str(tmp_path),soriano=True,default_back=path)
    geo=exporter._page_geometry()
    result=analyze_padding(path,_source_bleed_mm(path))
    assert result.zoom>1
    writer=PdfWriter(square_corners=True)
    ops=exporter._card_ops(writer,geo,path,0,0)
    # Corrected artwork still has the same 67x92 mm outer clip.
    clip=re.search(r"q ([\d.]+) ([\d.]+) ([\d.]+) ([\d.]+) re W n",ops)
    assert clip
    assert float(clip[3])==pytest.approx(_mm_to_pt(67),abs=0.001)
    assert float(clip[4])==pytest.approx(_mm_to_pt(92),abs=0.001)
    writer.add_page(geo.page_w,geo.page_h,ops)
    pdf=tmp_path/"test.pdf";writer.save(pdf)
    assert b"/Width 630 /Height 880" in pdf.read_bytes()
    assert path.read_bytes()==original
