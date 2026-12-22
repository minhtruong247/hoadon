from app.parsers.xml_parser import parse_xml_invoice


SAMPLE_TT78_XML = """<?xml version="1.0" encoding="UTF-8"?>
<HDon>
  <DLHDon>
    <TTChung>
      <KHMSHDon>1</KHMSHDon>
      <KHHDon>C26TAA</KHHDon>
      <SHDon>00001234</SHDon>
      <NLap>2026-10-15</NLap>
      <HTTToan>TM/CK</HTTToan>
    </TTChung>
    <NDHDon>
      <NBan>
        <Ten>CÔNG TY TNHH DƯỢC PHẨM MIỀN NAM</Ten>
        <MST>0309998888</MST>
        <DChi>123 Nguyễn Văn Cừ, TP.HCM</DChi>
      </NBan>
      <NMua>
        <Ten>BỆNH VIỆN MẮT SÀI GÒN - CẦN THƠ</Ten>
        <MST>1800688997</MST>
        <DChi>717 Đường 3/2, Cần Thơ</DChi>
      </NMua>
      <DSHHDVu>
        <HHDVu>
          <STT>1</STT>
          <THHDVu>Dung dịch nhỏ mắt A</THHDVu>
          <DVTinh>Lọ</DVTinh>
          <SLuong>200</SLuong>
          <DGia>15000</DGia>
          <ThTien>3000000</ThTien>
          <TSuat>5%</TSuat>
          <TTKhac>
            <TTin><TTruong>SoLo</TTruong><DLieu>SL2026</DLieu></TTin>
            <TTin><TTruong>HanSD</TTruong><DLieu>2028-06-30</DLieu></TTin>
          </TTKhac>
        </HHDVu>
        <HHDVu>
          <STT>2</STT>
          <THHDVu>Bông gạc vô trùng</THHDVu>
          <DVTinh>Gói</DVTinh>
          <SLuong>50</SLuong>
          <DGia>20000</DGia>
          <ThTien>1000000</ThTien>
          <TSuat>8%</TSuat>
        </HHDVu>
      </DSHHDVu>
      <TToan>
        <TgTCThue>4000000</TgTCThue>
        <TgTThue>230000</TgTThue>
        <TgTTTBSo>4230000</TgTTTBSo>
      </TToan>
    </NDHDon>
  </DLHDon>
  <MCCQT>00AABBCCDD11223344</MCCQT>
</HDon>
"""


def test_parse_tt78_xml():
    inv = parse_xml_invoice(SAMPLE_TT78_XML.encode("utf-8"), filename="sample.xml")
    assert inv.serial == "1C26TAA"
    assert inv.invoice_number == "00001234"
    assert inv.invoice_date == "15/10/2026"
    assert inv.cqt_code == "00AABBCCDD11223344"
    assert inv.seller.tax_code == "0309998888"
    assert len(inv.items) == 2

    it1 = inv.items[0]
    assert it1.lot_number == "SL2026"
    assert it1.expiry_date == "30/06/2028"
    assert it1.vat_amount == 150000.0
    assert it1.amount_after_tax == 3150000.0
    assert it1.unit_price_after_tax == 15750.0

    it2 = inv.items[1]
    assert it2.vat_amount == 80000.0
    assert it2.amount_after_tax == 1080000.0
    assert it2.unit_price_after_tax == 21600.0

    assert inv.total_before_tax == 4000000.0
    assert inv.total_vat == 230000.0
    assert inv.total_after_tax == 4230000.0
    assert not inv.warnings
