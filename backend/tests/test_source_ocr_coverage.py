"""Source evidence must finish every OCR page before it can support accounting."""
import importlib
import unittest
from unittest.mock import MagicMock,patch

with patch('boto3.client',return_value=MagicMock()):
    ocr=importlib.import_module('app.services.textract_service')

class SourceOCRTests(unittest.TestCase):
    def test_all_result_pages_and_line_confidence_are_preserved(self):
        client=MagicMock()
        client.start_document_analysis.return_value={'JobId':'isolated-job'}
        client.get_document_analysis.side_effect=[
            {'JobStatus':'SUCCEEDED','DocumentMetadata':{'Pages':2},'NextToken':'second',
             'Blocks':[{'Id':'p','BlockType':'PAGE'},
                       {'Id':'a','BlockType':'LINE','Text':'First page','Confidence':98}]},
            {'Blocks':[{'Id':'b','BlockType':'LINE','Text':'Second page','Confidence':70}]}]
        with patch.object(ocr,'textract_client',client): result=ocr.extract_text_from_s3('isolated-source')
        self.assertEqual(result['raw_text'],'First page\nSecond page')
        self.assertEqual(result['avg_confidence'],84)
        self.assertEqual(result['coverage'],{'complete':True,'total_pages':2})

    def test_partial_job_and_page_warnings_cannot_claim_complete_coverage(self):
        for result in ({'JobStatus':'PARTIAL_SUCCESS'},
                       {'JobStatus':'SUCCEEDED','Warnings':[{'Pages':[2]}]}):
            client=MagicMock(); client.get_document_analysis.return_value=result
            with patch.object(ocr,'textract_client',client),self.assertRaises(Exception):
                ocr.extract_text_from_s3('isolated-source')

    def test_ocr_polling_has_a_bounded_deadline(self):
        with patch.object(ocr,'textract_client',MagicMock()),patch.object(
            ocr.time,'monotonic',side_effect=[0,181]),self.assertRaises(TimeoutError):
            ocr.extract_text_from_s3('isolated-source')

    def test_repeated_pagination_token_is_rejected(self):
        client=MagicMock(); client.get_document_analysis.side_effect=[
            {'JobStatus':'SUCCEEDED','Blocks':[],'NextToken':'same'},
            {'Blocks':[],'NextToken':'same'}]
        with patch.object(ocr,'textract_client',client),self.assertRaises(TimeoutError):
            ocr.extract_text_from_s3('isolated-source')
