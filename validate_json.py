import json
import jsonschema
import os
import sys

def validate_json(json_file_path, schema_file_path):
    """Validate one file; print one line, ``Validating <file>: SUCCESS|FAILURE``
    (the file name only, issue #33), and the error below it on failure."""
    label = f"Validating {os.path.basename(json_file_path)}"
    try:
        with open(json_file_path, 'r', encoding='utf-8') as f:
            json_data = json.load(f)
        with open(schema_file_path, 'r', encoding='utf-8') as f:
            schema_data = json.load(f)

        jsonschema.validate(instance=json_data, schema=schema_data)
        print(f"{label}: SUCCESS")
        return True
    except jsonschema.exceptions.ValidationError as e:
        # Where and what, not the whole schema and document (issue #33).
        print(f"{label}: FAILURE")
        print(f"  {e.json_path}: {e.message[:300]}")
        return False
    except FileNotFoundError:
        print(f"{label}: FAILURE (file not found: {json_file_path} or {schema_file_path})")
        return False
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        print(f"{label}: FAILURE (not valid JSON: {e})")
        return False

def find_findings_files():
    """Find *-findings.json in exports/ and each export folder exports/<design>/.

    history/ (earlier runs) sits one level deeper and is not searched.
    """
    findings_dir = 'exports'
    if not os.path.isdir(findings_dir):
        return []
    dirs = [findings_dir] + [
        os.path.join(findings_dir, d) for d in sorted(os.listdir(findings_dir))
        if os.path.isdir(os.path.join(findings_dir, d))
    ]
    return [
        os.path.join(d, f)
        for d in dirs
        for f in sorted(os.listdir(d))
        if f.endswith('-findings.json')
    ]


if __name__ == "__main__":
    # Error messages echo JSON content (e.g. Greek letters in the ontology);
    # don't crash on a Windows code-page stdout when piped.
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(errors='backslashreplace')

    ontology_json = 'ontology/ontology.json'
    ontology_schema = 'tests/ontology_schema.json'
    examples_json = 'examples/examples.json'
    examples_schema = 'tests/examples_schema.json'
    findings_schema = 'tests/findings_schema.json'

    all_valid = True

    if not validate_json(ontology_json, ontology_schema):
        all_valid = False
    if not validate_json(examples_json, examples_schema):
        all_valid = False

    # Findings: every design's under exports/, the schema sample, and any
    # extra paths on the command line. With --only, just the paths given
    # (run_review.py checks the one design it reviewed, issue #33).
    extra_args = [a for a in sys.argv[1:] if a.endswith('.json')]
    if '--only' in sys.argv[1:]:
        findings_files = extra_args
    else:
        findings_files = find_findings_files()
        sample = 'tests/sample_findings.json'
        if os.path.isfile(sample):
            findings_files.append(sample)
        findings_files.extend(extra_args)

    for fpath in findings_files:
        if not validate_json(fpath, findings_schema):
            all_valid = False

    if all_valid:
        print("All JSON files validated successfully.")
    else:
        print("Some JSON files failed validation.")
    # Non-zero on any failure: run_review and other pipelines rely on it.
    sys.exit(0 if all_valid else 1)
