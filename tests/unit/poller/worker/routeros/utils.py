import json


def write(tmp_path, files, version='7.20 (stable)'):
    """Write REST fixtures; files maps 'a/b' -> JSON-able."""
    (tmp_path / 'system_identity.json').write_text(json.dumps({'name': 'r1'}))
    (tmp_path / 'system_resource.json').write_text(
        json.dumps({'version': version}))
    for path, data in files.items():
        (tmp_path / (path.replace('/', '_') + '.json')).write_text(
            json.dumps(data))
    return tmp_path
