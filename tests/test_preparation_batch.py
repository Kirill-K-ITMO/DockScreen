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


def test_deadline_and_worker_replacement(tmp_path):
    import threading
    from src.preparation.worker import Worker, stage_seconds
    converter = LigandConverter(tmp_path)
    assert converter.preparation_timeout == 900
    worker = Worker(threading.Event())
    converter._preparation_local.worker = worker
    converter.preparation_timeout = .01
    try:
        assert not converter.convert_single("late", "CCO")
        assert worker.process is None
        assert converter.last_preparation_details["category"] == "timeout"
        assert not (converter.output_dir / "late.pdbqt").exists()
        converter.preparation_timeout = 90
        assert converter.convert_single("ready", "CCO")
        assert converter.prepared_results["ready"]["preparation_details"]["stage"] == "pdbqt"
    finally:
        worker.close()
    assert 0 < stage_seconds("embedding_1", 5, 50) < stage_seconds("embedding_1", 90, 50) < 50
    assert stage_seconds("pdbqt", 5, 20) == 20
