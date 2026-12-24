import copy
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from openpyxl import Workbook, load_workbook
from tests.test_percenty_takeover import inputs, NOW
from src.services.percenty_takeover import Hold, plan_one
from src.services.percenty_takeover_esm import price_rows, export_prices


def fixture():
    plan = plan_one(*inputs('gmarket'), now=NOW)
    audit = dict(market='gmarket', account='gocosmos', site_product_id='123',
                 id_kind='site_product_id', seller_code='a'*24, sale_price=10000,
                 observed_at=NOW, seller_discount_active=False, evidence='test-only')
    return [plan], {plan['key']: audit}


class EsmTests(unittest.TestCase):
    def setUp(self):
        # No Gmarket rate lives in code; the fixture supplies one the way the owner would (env).
        import os
        env = patch.dict(os.environ, {"MARKET_COMMISSION_PCT_GMARKET": "13"})
        env.start()
        self.addCleanup(env.stop)

    def test_verified_price(self):
        plans, audits = fixture()
        self.assertEqual(price_rows(plans, audits, now=NOW), [('123', plans[0]['target_buyer_price'])])
    def test_evidence_guard(self):
        for field, value in [('id_kind','master_product_id'), ('account','other'),
                             ('seller_code','wrong'), ('seller_discount_active',True),
                             ('sale_price',9999), ('observed_at',NOW-3601), ('evidence','')]:
            plans, audits = fixture(); audits[plans[0]['key']][field] = value
            with self.subTest(field=field), self.assertRaises(Hold):
                price_rows(plans, audits, now=NOW)
    def test_duplicate_empty_and_overflow(self):
        plans, audits = fixture()
        for values in ([], plans*2, plans*501):
            with self.assertRaises(Hold): price_rows(values, audits, now=NOW)
    def test_tampered_or_expired_plan(self):
        plans, audits = fixture()
        with self.assertRaises(Hold): price_rows(plans, audits, now=NOW+3601)
        plans[0]['target_buyer_price'] += 10
        with self.assertRaises(Hold): price_rows(plans, audits, now=NOW)
    def test_workbook_preserves_instructions_and_refuses_overwrite(self):
        plans, audits = fixture()
        with tempfile.TemporaryDirectory() as folder:
            template, output = Path(folder)/'template.xlsx', Path(folder)/'output.xlsx'
            book = Workbook(); sheet=book.active; sheet.title='Sheet1'
            sheet['B4']='instructions'; sheet['B5']='example'; sheet['B6']='stale'
            book.save(template); book.close()
            digest=hashlib.sha256(template.read_bytes()).hexdigest()
            with self.assertRaisesRegex(Hold,'unverified_template'):
                export_prices(template, output, plans, audits, now=NOW)
            with patch('src.services.percenty_takeover_esm.TEMPLATE_SHA256',digest):
                result=export_prices(template, output, plans, audits, now=NOW)
                before=output.read_bytes()
                with self.assertRaises(FileExistsError):
                    export_prices(template, output, plans, audits, now=NOW)
                self.assertEqual(output.read_bytes(),before)
            self.assertFalse(result['uploaded'])
            book=load_workbook(output); sheet=book.active
            self.assertEqual(sheet['B4'].value,'instructions')
            self.assertEqual(sheet['B5'].value,'example')
            self.assertEqual(sheet['B6'].value,'123')
            self.assertEqual(sheet['C6'].value,plans[0]['target_buyer_price'])
            self.assertIsNone(sheet['B7'].value)
            book.close()

if __name__ == '__main__': unittest.main()
