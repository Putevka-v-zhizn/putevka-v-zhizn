import json

from django.core.signing import TimestampSigner
from django.http import Http404
from django.test import SimpleTestCase

from core.ai_tasks import AiFileReference, open_file_from_token


class AiFileReferenceTests(SimpleTestCase):
    def test_reads_legacy_token(self):
        payload = ["review_by_tutor", "interview", 42, "video"]
        token = TimestampSigner(salt="ai-file").sign(json.dumps(payload))

        self.assertEqual(AiFileReference.from_token(token), AiFileReference(*payload))

    def test_writes_legacy_payload(self):
        reference = AiFileReference("scholar_form", "scholarvideo", 42, "schedule_file")

        raw = TimestampSigner(salt="ai-file").unsign(reference.to_token())

        self.assertEqual(raw, json.dumps(["scholar_form", "scholarvideo", 42, "schedule_file"]))

    def test_rejects_signed_payload_with_wrong_number_of_fields(self):
        token = TimestampSigner(salt="ai-file").sign(json.dumps(["review_by_tutor", "interview", 42]))

        with self.assertRaisesMessage(Http404, "File token is invalid"):
            open_file_from_token(token)
