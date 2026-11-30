"""Summarize delivered case results from their final JSON files."""
import argparse
import json
from pathlib import Path
from np_validate import _count_by


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('results', nargs='+')
    parser.add_argument('--out', required=True)
    args = parser.parse_args()
    rows = []
    for filename in args.results:
        result = json.loads(Path(filename).read_text(encoding='utf-8-sig'))
        graph = result['nanopub']
        rows.append({'result': str(Path(filename).resolve()), 'case_id': result.get('case_id'),
                     'status': result['status'], 'assertions': len(graph['assertions']),
                     'relations': len(graph['relations']), 'unresolved_count': len(graph['unresolved']),
                     'unresolved_summary': _count_by(graph['unresolved'], 'reason'),
                     'question_coverage': graph.get('quality', {}).get('question_coverage'),
                     'failed_checks': [c['id'] for c in graph['quality']['checks'] if not c['passed']]})
    data = {'cases': rows, 'success': all(r['status'] == 'success' and not r['failed_checks'] for r in rows)}
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0 if data['success'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
