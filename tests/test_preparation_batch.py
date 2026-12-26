from src.preparation.ligands import LigandConverter
from src.core.cpu_budget import configure_project_cpu


def test_parallel_equivalence_and_duplicates(tmp_path):
    rows = [('a', 'CCO'), ('b', 'CCN'), ('c', 'OCC'), ('d', 'c1ccccc1')]
    hashes = []
    for jobs in (1, 2):
        root = tmp_path / str(jobs)
        budget = configure_project_cpu(root, jobs)
        converter = LigandConverter(root)
        converter.preparation_workers = 4
        stats = converter.convert_list(rows, force=True)
        assert stats['success'] == 3 and stats['cached'] == 1
        assert list(converter.prepared_results) == list('abcd')
        assert 0 < budget.peak <= jobs and budget.active == 0
        hashes.append([x['artifact_sha'] for x in converter.prepared_results.values()])
        assert converter.convert_list(rows)['cached'] == 4
    assert hashes[0] == hashes[1]
