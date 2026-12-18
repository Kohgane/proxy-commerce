"""월별 정산 화면과 파일에 같은 범위·같은 계산 결과를 쓴다."""
import calendar
import csv
import io
from datetime import datetime

from .sheets_adapter import kst_today


def month_range(raw):
    month = (raw or kst_today()[:7]).strip()
    d = datetime.strptime(month, "%Y-%m")
    if len(month) != 7 or d.year not in range(2, 9999):
        raise ValueError("month")
    end = calendar.monthrange(d.year, d.month)[1]
    return month, {"date_from": month + "-01", "date_to": f"{month}-{end}"}


def safe_cell(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def _rows(summary):
    yield ["마켓", "주문번호", "집계", "판매가", "도착원가", "수수료", "수수료율(%)", "수수료 기준",
           "국내배송비", "순이익", "마진율(%)", "상품원가", "해외배송", "관부가세"]
    for r in summary["rows"]:
        yield [safe_cell(r["marketplace"]), safe_cell(r["order_id"]), r["reason"] or "포함",
               r["sale_krw"] if r["complete"] else None, r["landed_cost_krw"], r["fee_krw"],
               r["fee_rate_pct"], "추정" if r["fee_estimated"] else "적용", r["domestic_krw"],
               r["net_krw"], r["margin_pct"], r["goods_krw"], r["ship_krw"], r["duty_krw"]]


def export(summary, fmt):
    if fmt == "csv":
        buf = io.StringIO()
        csv.writer(buf).writerows(_rows(summary))
        return buf.getvalue().encode("utf-8-sig"), "text/csv"
    from openpyxl import Workbook
    book = Workbook(write_only=True)
    sheet = book.create_sheet("월별 정산")
    for row in _rows(summary):
        sheet.append(row)
    buf = io.BytesIO()
    book.save(buf)
    return buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
