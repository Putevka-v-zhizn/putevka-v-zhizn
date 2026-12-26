"""Build cleaned case snapshots independently of pagination and transport."""

import hmac
import json
import time
from datetime import date, datetime, timezone
from decimal import Decimal

from .redaction import Cleaner, RedactionError
from .schema import PROGRAMS, TABLES, registry_version


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _strings(item)


def _clean_value(value, cleaner, preserve_objects=False):
    if isinstance(value, str):
        return cleaner.clean(value)
    if isinstance(value, list):
        return [_clean_value(item, cleaner, preserve_objects) for item in value]
    if isinstance(value, dict):
        if preserve_objects:
            result = {}
            for key, item in value.items():
                key = cleaner.clean(str(key))
                if key in result:
                    raise RedactionError('redacted_json_key_collision')
                result[key] = _clean_value(item, cleaner, True)
            return result
        # JSON keys can contain personal data too; don't trust them as schema keys.
        return [{"key": cleaner.clean(str(key)), "value": _clean_value(item, cleaner)} for key, item in value.items()]
    if isinstance(value, Decimal):
        return str(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    raise RedactionError("unsupported_value")


def _age_group(birth_date):
    if not isinstance(birth_date, date):
        return "unknown"
    today = datetime.now(timezone.utc).date()
    years = today.year - birth_date.year - ((today.month, today.day) < (birth_date.month, birth_date.day))
    if years < 0 or years > 110:
        return "unknown"
    return "under_14" if years < 14 else "14_17" if years < 18 else "18_24" if years < 25 else "25_plus"


def build_case_snapshot(database, ner, case_id, opaque_id):
    """Read one case and return only its cleaned snapshot, or None if absent."""
    records, program = [], None
    with database.read() as reader:
        for candidate in PROGRAMS:
            for pk in reader.root_ids(candidate):
                if hmac.compare_digest(case_id, opaque_id(candidate, pk)):
                    records, program = reader.load_case(candidate, pk), candidate
                    break
            if program:
                break
        data_as_of = reader.data_as_of
    if not records:
        return None
    cleaner = Cleaner(ner)
    # Participant identities first, so first-name/surname occurrences agree.
    for category in ("participant", "person", "place", "organization", "address", "document", "bank", "contact"):
        for table, row in records:
            for field, kind in TABLES[table].identities:
                if kind == category:
                    cleaner.register(row.get(field), kind)
    # Known birth date also removes ISO and conventional prose representations.
    for table, row in records:
        birth = row.get(TABLES[table].age_field) if TABLES[table].age_field else None
        if isinstance(birth, date):
            for value in (birth.isoformat(), birth.strftime("%d.%m.%Y"), birth.strftime("%d/%m/%Y")):
                cleaner.register(value, "document")
    texts = [text for table, row in records for field in TABLES[table].output for text in _strings(row.get(field))]
    cleaner.prepare(texts)
    entries, seen, export_error = [], set(), False
    included = {(table, row["id"]) for table, row in records}
    participant = next((row["id"] for table, row in records if table == "auth_user"), None)
    for table, row in records:
        if (table, row["id"]) in seen or not TABLES[table].output:
            continue
        seen.add((table, row["id"]))
        record_id = opaque_id(table, row["id"])
        links = {field.removesuffix("_id"): opaque_id(target, row[field])
                 for field, target in TABLES[table].references.items()
                 if TABLES[target].output and (target, row.get(field)) in included}
        if participant:
            links["participant"] = opaque_id("participant", participant)
        fields = {field: _clean_value(row.get(field), cleaner) for field in TABLES[table].output}
        if TABLES[table].age_field:
            fields["age_group"] = _age_group(row.get(TABLES[table].age_field))
        for field, value in fields.items():
            encoding = "scalar"
            export_json = None
            if isinstance(value, (list, dict)):
                try:
                    export_json = json.dumps(_clean_value(row[field], cleaner, preserve_objects=True), ensure_ascii=False)
                except RedactionError:
                    export_error = True
                value = json.dumps(value, ensure_ascii=False)
                encoding = "json"
            elif isinstance(value, str):
                encoding = "text"
            entries.append({"record_id": record_id, "section": table, "links": links,
                            "field": field, "value": value, "encoding": encoding, '_export_json': export_json})
    return {"case_id": case_id, "program": program, "entries": entries, "data_as_of": data_as_of,
            "root_record_id": opaque_id(PROGRAMS[program][0], records[0][1]['id']),
            "registry_version": registry_version(), 'export_error': export_error, "created": time.monotonic()}
