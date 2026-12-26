from src.version import APP_NAME, __version__
"""application - DockScreen module."""

import logging
from pathlib import Path
from typing import Optional, Dict

from src.core.cpu_budget import configure_project_cpu, project_budget, available_cpus
from src.preparation.ligands import LigandConverter
from src.docking.vina import AutoDockVina
from src.docking.affinity import AffinityCalculator
from src.reporting.docking import ReportGenerator
from src.core.cache_manager import CacheManager
from src.core.project import ProjectUtils
from src.core.database import DockingDatabase
from src.ui.console import (
    print_app_header, print_header, print_success,
    print_error, print_info, console
)

class DockScreenApp:
    """
    Main DockScreen application class.
    Integrates the modules and provides the terminal interface.
    """
    
    def __init__(self, project_root: Optional[Path] = None):
        """
        Initialize the application.
        
        Args:
            project_root: Project root directory
        """
        self.project_root = Path(project_root or Path(__file__).resolve().parents[2]).resolve()
        
        project_budget(self.project_root)

        # Initialize modules
        self.converter = LigandConverter(project_root=self.project_root)
        self._docker = None
        self.calculator = AffinityCalculator()
        self.reporter = ReportGenerator(project_root=self.project_root)
        self.cache_mgr = CacheManager(project_root=self.project_root)
        self.utils = ProjectUtils(project_root=self.project_root)
        self.database = DockingDatabase(
            db_file=self.project_root / "output" / "experiments.db"
        )
        
        # Configure logging
        self._setup_logging()
        
        self.logger = logging.getLogger(__name__)
    
    def _setup_logging(self):
        """Configure application logging."""
        log_file = self.project_root / "output" / "cache" / "dockscreen.log"
        log_file.parent.mkdir(parents=True, exist_ok=True)
        
        self._log_handler = logging.FileHandler(log_file, encoding="utf-8")
        self._log_handler.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s - %(message)s"))
        logging.getLogger().addHandler(self._log_handler)

    @property
    def docker(self):
        if self._docker is None:
            self._docker = AutoDockVina(project_root=self.project_root)
        return self._docker

    def close(self):
        if getattr(self, "_closed", False):
            return
        self._closed = True
        self.database.close()
        logging.getLogger().removeHandler(self._log_handler)
        self._log_handler.close()

    def show_menu(self):
        pool=project_budget(self.project_root)
        console.print(f"\n[bold cyan]{APP_NAME} - main menu[/bold cyan]")
        console.print(f"CPU budget: {pool.total}; maximum threads per Vina job: {pool.per_job}")
        groups=[('Screening',[(1,'Docking'),(2,'SMILES to PDBQT'),(3,'Ligand list'), (18,'QSARtuna training / model screening')]),
                ('Results',[(4,'HTML/CSV reports'),(5,'Statistics'),(6,'Export ZIP'),
                            (7,'Experiment history'),(8,'Database report'),(14,'Local ADMET / HTML report'),
                            (15,'Pareto selection from CSV'), (16,'SMAA / Pareto + SMAA / HTML'),
                            (17,'CSV report → ADMET / Pareto / SMAA')]),
                ('Settings',[(9,'Readiness check'),(10,'CPU budget'),(22,'Ligand preparation'),(11,'Cache statistics'),
                             (12,'Clear cache'),(13,'Project status'),(19,'PyTorch device: auto / gpu / cpu')])]
        for title,items in groups:
            console.print(title,style='bold')
            for number,label in items:
                console.print(f'  {number:>2}  {label}')
        console.print('   0  Exit')

    def qsar(self):
        from src.qsar.interface import menu
        from src.ui.docking_menu import docking_menu
        menu(self.project_root, console,docking_callback=lambda library,provenance:
             docking_menu(self,console,library_path=library,source_metadata=provenance))

    def configure_torch_device(self):
        from src.core.torch_device import requested_device, save_device
        current = requested_device(self.project_root)
        console.print(f'PyTorch mode: {current}. Applies to ADMET and neural QSAR; Vina is unchanged.')
        console.print('auto: visible NVIDIA CUDA GPU when supported, otherwise CPU. '
                      'gpu: require CUDA, without CPU fallback. A CPU PyTorch build cannot use a GPU.')
        choice = console.input('Save PyTorch mode [auto/gpu/cpu] (Enter = keep): ').strip().lower()
        if choice:
            save_device(self.project_root, choice)
            console.print(f'PyTorch mode saved: {choice}. Effective device is recorded when a module starts.')

    def admet_report(self):
        """Enrich a saved screening run without repeating docking."""
        from src.admet.workflow import prepare_run, available_runs, enrich_run
        from src.reporting.combined import generate_combined_report
        runs = available_runs(self.project_root)
        if not runs:
            print_info('No completed runs with saved molecule identities. Finish docking first.')
            return
        for i, path in enumerate(runs, 1):
            console.print(f'{i}: {path.name}', markup=False)
        choice = int(console.input('Run number (default 1): ').strip() or '1')
        if not 1 <= choice <= len(runs): raise ValueError('Invalid run number')
        run = prepare_run(self.project_root, runs[choice - 1])
        if run != runs[choice - 1]:
            console.print(f'Saved docking imported without recalculation: {run.name}', markup=False)
            console.print('Legacy menu SMILES are recovered from saved results; original CSV bytes were not retained.', markup=False)
        mode = console.input('1 Predict all, 2 Predict best N for one target, 3 Report only (default 3): ').strip() or '3'
        if mode not in ('1', '2', '3'): raise ValueError('Invalid mode')
        if mode != '3':
            top, target = None, None
            if mode == '2':
                import json
                summary = json.loads((run / 'summary.json').read_text(encoding='utf-8'))
                console.print('Available targets: ' + ', '.join(summary.get('receptors', [])), markup=False)
                target = console.input('Exact receptor/profile ID: ').strip()
                top = int(console.input('Number of best rows: ').strip())
            supplied = console.input('ADMET Python path (Enter = .venv): ').strip().strip('"')
            python = Path(supplied) if supplied else None
            if python is not None and not python.is_absolute(): python = self.project_root / python
            result = enrich_run(self.project_root, run, python_executable=python,
                                top_n=top, target=target, batch_size=16, timeout=600)
            console.print(f"ADMET: successful rows {result.get('successful_rows',0)}; failed {result.get('failed',0)}; cached structures {result.get('cache_hits',0)}.",markup=False)
            if result.get('error'): console.print(f"ADMET error: {result['error']}",markup=False)
        path = generate_combined_report(self.project_root, run)
        console.print(f'Open in your browser: {path}', markup=False)
        if (run / 'admet.json').is_file():
            from src.reporting.admet import generate_run_reports
            for report in generate_run_reports(self.project_root, run):
                console.print(f'Docking + ADMET report: {report}', markup=False)
        console.print('Use menu item 15 to configure objectives and thresholds in CSV.', markup=False)

    def check_readiness(self):
        from src.core.preflight import check_project, display
        display(check_project(self.project_root), console)

    def pareto_csv(self):
        from src.reporting.pareto_csv import pareto_csv_menu
        pareto_csv_menu(self.project_root, console)

    def smaa_preferences(self):
        from src.analysis.smaa_workflow import smaa_menu
        smaa_menu(self.project_root, console)

    def csv_analysis(self):
        from src.analysis.csv_workflow import csv_analysis_menu
        csv_analysis_menu(self.project_root, console)

    def configure_preparation(self):
        from src.core.calculation_cache import atomic_json
        from src.core.cpu_budget import positive
        c = self.converter
        try:
            jobs = positive(int(console.input(f"Preparation jobs (current {c.preparation_workers}, capped at CPU budget): ").strip() or c.preparation_workers), "workers")
            timeout = positive(int(console.input(f"Seconds per ligand (current {c.preparation_timeout}): ").strip() or c.preparation_timeout), "timeout")
            from src.preparation.failures import MODES
            console.print("Retry failures: skip = reuse completed errors, timeouts = retry timeouts only, all = retry all failures")
            mode = console.input(f"Retry mode (current {c.retry_mode}): ").strip().lower() or c.retry_mode
            if mode not in MODES:
                raise ValueError("Choose skip, timeouts or all")
            atomic_json(c.settings_file, dict(workers=jobs, timeout=timeout, retry=mode))
            c.retry_mode = mode
            c.preparation_timeout = timeout
            c.preparation_workers = jobs
            print_success("Ligand preparation settings saved")
        except (ValueError, OSError) as error:
            console.print(str(error), markup=False)

    def configure_cpu(self):
        pool=project_budget(self.project_root)
        try:
            total=int(console.input(f"Total logical CPU budget (1-{available_cpus()}, currently {pool.total}): ").strip() or pool.total)
            per_job=int(console.input(f"Maximum threads per Vina job (currently {pool.per_job}): ").strip() or pool.per_job)
            pool=configure_project_cpu(self.project_root,total,per_job)
            print_success(f"Saved: total CPU budget {pool.total}, maximum per Vina job {pool.per_job}")
        except (ValueError,RuntimeError) as error:
            print_error(str(error))

    
    def convert_smiles(self):
        """Start SMILES-to-PDBQT conversion."""
        print_header("🔄 SMILES → PDBQT conversion", "Prepare ligands for docking")
        
        ligands_csv = self.project_root / "data" / "ligands.csv"
        if not ligands_csv.exists():
            print_error("File data/ligands.csv not found!")
            console.print("[dim]  Create data/ligands.csv with name and smiles columns[/dim]")
            return
        
        force_option = console.input("\n[cyan]Force recomputation, including cached successes and failures? [y/N]:[/cyan] ").strip().lower()
        force = force_option in ['да', 'yes', 'y', 'д']
        
        stats=self.converter.convert_from_csv(force=force)
        if stats.get("input_error"):
            print_error(f"CSV error: {stats['input_error']}")
            return
        console.print(f"Prepared: {stats['success']}; cache hits: {stats['cached']}; errors: {stats['failed']}")
        if stats.get("skipped") or stats.get("timeouts"):
            console.print(f"Previous failures skipped: {stats['skipped']} | New timeouts: {stats['timeouts']}")
        for name,reason in stats['errors']:
            print_error(f"{name}: {reason}")
        if stats['failed']==0:
            print_success("Conversion complete!")
    
    def view_ligands(self):
        """Display the ligand list."""
        print_header("📋 Ligand list", "All molecules in the project")
        
        ligands = self.utils.load_ligands_from_csv()
        
        if not ligands:
            print_error("No ligands found in data/ligands.csv")
            return
        
        console.print(f"\n[bold]Total ligands:[/bold] [cyan]{len(ligands)}[/cyan]")
        console.print("\n[dim]First 20 ligands:[/dim]")
        
        from rich.table import Table
        
        table = Table(show_header=True, header_style="bold cyan")
        table.add_column("№", justify="right", style="dim")
        table.add_column("Name", style="cyan")
        table.add_column("SMILES", style="white")
        
        for i, lig in enumerate(ligands[:20], 1):
            smiles_short = lig['smiles'][:50] + "..." if len(lig['smiles']) > 50 else lig['smiles']
            table.add_row(str(i), lig['name'], smiles_short)
        
        console.print(table)
        
        if len(ligands) > 20:
            console.print(f"\n[dim]... and another {len(ligands) - 20} ligands[/dim]")

    def docking(self):
        from src.ui.docking_menu import docking_menu
        docking_menu(self, console)

    def generate_reports(self, exhaustiveness: int = None, *, run_dir=None, admet=None):
        """Generate HTML and CSV reports."""
        print_header("📄 Report generation", "HTML and CSV results")
        
        results_json = Path(run_dir) / 'results.json' if run_dir is not None else self.project_root / "output" / "cache" / "docking_results.json"
        
        if not results_json.exists():
            print_error("Docking results not found!")
            console.print("[dim]  Run docking first (option 1)[/dim]")
            return
        
        import json
        with open(results_json, 'r', encoding='utf-8') as f:
            docking_results = json.load(f)
        if admet is None:
            from src.reporting.admet import report_context
            if run_dir is not None:
                admet = report_context(self.project_root, run_dir)
            else:
                from src.admet.workflow import available_runs
                for candidate in available_runs(self.project_root):
                    if ((candidate / 'admet.json').is_file() and
                        json.loads((candidate / 'results.json').read_text(encoding='utf-8')) == docking_results):
                        admet = report_context(self.project_root, candidate)
                        run_dir = candidate
                        break
        
        if not docking_results:
            print_error("Docking results are empty")
            return
        
        console.print(f"\n[dim]Results found for {len(docking_results)} ligands[/dim]")
        console.print("[dim]Estimating Ki/pKi from docking scores at 298.15 K (not experimental values)...[/dim]")
        
        enriched_results = self.calculator.process_docking_results(docking_results)
        
        title = console.input("\n[cyan]Report title (Enter = default):[/cyan] ").strip()
        if not title:
            title = "Docking results"
        
        html_path, csv_path = self.reporter.generate_reports(
            enriched_results, title=title, exhaustiveness=exhaustiveness, admet=admet,
            output_dir=Path(run_dir) / 'reports' if run_dir is not None else None
        )
        
        print_success("Reports created:")
        console.print(f"  📄 [cyan]HTML:[/cyan] {html_path}")
        console.print(f"  📊 [cyan]CSV:[/cyan] {csv_path}")
    
    def view_statistics(self):
        """Display result statistics."""
        print_header("📊 Result statistics", "Docking data analysis")
        
        results_json = self.project_root / "output" / "cache" / "docking_results.json"
        
        if not results_json.exists():
            print_error("Docking results not found")
            return
        
        import json
        with open(results_json, 'r', encoding='utf-8') as f:
            docking_results = json.load(f)
        
        enriched_results = self.calculator.process_docking_results(docking_results)
        
        proteins = set()
        for ligand_data in enriched_results.values():
            proteins.update(ligand_data.keys())
        
        proteins = sorted(proteins)
        
        console.print(f"\n[bold]Ligands:[/bold] [cyan]{len(enriched_results)}[/cyan]")
        console.print(f"[bold]Receptors:[/bold] [cyan]{len(proteins)}[/cyan]")
        console.print(f"[bold]Total docking calculations:[/bold] [yellow]{sum(len(values) for values in enriched_results.values())}[/yellow]")
        
        console.print(f"Estimated Ki/pKi from docking score at {self.calculator.temperature:g} K; not experimental affinity.")
        from rich.table import Table
        
        for protein in proteins:
            stats = self.calculator.calculate_statistics(enriched_results, protein)
            
            table = Table(title=f"[bold cyan]{protein}[/bold cyan]", show_header=True)
            table.add_column("Parameter", style="cyan")
            table.add_column("Value", style="white")
            
            if stats['delta_g']:
                table.add_row("ΔG (min)", f"{stats['delta_g']['min']:.2f} kcal/mol")
                table.add_row("ΔG (max)", f"{stats['delta_g']['max']:.2f} kcal/mol")
                table.add_row("ΔG (mean)", f"{stats['delta_g']['mean']:.2f} kcal/mol")
            
            if stats['ki']:
                table.add_row("Ki (min)", stats['ki']['min_formatted'])
                table.add_row("Ki (max)", stats['ki']['max_formatted'])
            
            if stats['pki']:
                table.add_row("pKi (min)", f"{stats['pki']['min']:.2f}")
                table.add_row("pKi (max)", f"{stats['pki']['max']:.2f}")
                table.add_row("pKi (mean)", f"{stats['pki']['mean']:.2f}")
            
            console.print(table)
            console.print()
            
            top = self.calculator.get_best_ligands_by_pki(enriched_results, protein, n=5)
            console.print(f"[bold]Top 5 ligands for {protein}:[/bold]")
            for i, (name, dg, pki) in enumerate(top, 1):
                console.print(f"  {i}. [cyan]{name}[/cyan]: ΔG={dg:.2f}, pKi={pki:.2f}")
            console.print()

    def export_to_zip(self):
        """Export results to ZIP."""
        print_header("📦 Export to ZIP", "Archive results")
        
        console.print("[dim]Export one run: reports, hits, metadata and referenced poses. No database or calculation cache.[/dim]")
        run_name = console.input("[cyan]Run directory (Enter = latest completed run):[/cyan] ").strip()
        run_dir = Path(run_name) if run_name else None
        include_logs = console.input("\n[cyan]Include this run's logs? [y/N]:[/cyan] ").strip().lower() in ['да', 'yes', 'y', 'д']
        
        output_name = console.input("[cyan]ZIP filename (Enter = automatic):[/cyan] ").strip()
        output_file = Path(output_name) if output_name else None
        
        try:
            overwrite = False
            if output_file is not None:
                candidate = output_file if output_file.is_absolute() else self.project_root/output_file
                import zipfile
                if (candidate.suffix.lower() == '.zip' and not candidate.is_symlink()
                        and candidate.is_file() and zipfile.is_zipfile(candidate)):
                    overwrite = console.input('[cyan]Replace this existing ZIP? [y/N]:[/cyan] ').strip().lower() in ['да','yes','y','д']
                    if not overwrite:
                        print_info('Export cancelled. Choose a different ZIP filename to keep both archives.')
                        return
            zip_path = self.utils.export_results_to_zip(
                output_file=output_file,
                include_logs=include_logs,
                run_dir=run_dir,
                overwrite=overwrite
            )
            
            print_success("ZIP archive created:")
            console.print(f"  📦 [cyan]{zip_path}[/cyan]")
            console.print(f"  💾 Size: [yellow]{zip_path.stat().st_size / (1024*1024):.2f} MB[/yellow]")
        except Exception as e:
            print_error(f"Failed to create archive: {e}")
    
    def view_db_experiments(self):
        """Display experiment history from the database."""
        print_header("💾 Experiment history", "All runs stored in the database")
        
        experiments = self.database.get_experiment_list()
        
        if not experiments:
            print_info("No saved experiments")
            return
        
        from rich.table import Table
        
        table = Table(show_header=True, header_style="bold cyan")
        table.add_column("ID", justify="right")
        table.add_column("Name")
        table.add_column("Start")
        table.add_column("End")
        table.add_column("Status")
        
        for exp in experiments:
            status = "[green]✓[/green]" if exp['finished_at'] else "[yellow]⏳[/yellow]"
            table.add_row(
                str(exp['id']),
                exp['name'],
                exp['started_at'][:16] if exp['started_at'] else 'N/A',
                exp['finished_at'][:16] if exp['finished_at'] else 'N/A',
                status
            )
        
        console.print(table)
        console.print(f"\n[bold]Total experiments:[/bold] [cyan]{len(experiments)}[/cyan]")
    
    def generate_db_report(self):
        """Generate db-report.html from the database."""
        print_header("📊 Database report", "History of all docking calculations")
        
        experiments = self.database.get_experiment_list()
        
        if not experiments:
            print_error("No data in the database")
            return
        
        console.print(f"\n[dim]Experiments in the database: {len(experiments)}[/dim]")
        console.print("[dim]Generating report...[/dim]")
        
        db_data = self.database.export_for_report()
        
        report_path = self.reporter.generate_db_report(db_data)
        
        print_success("Database report created:")
        console.print(f"  📄 [cyan]{report_path}[/cyan]")
    
    def cache_statistics(self):
        """Cache statistics."""
        print_header("📊 Cache statistics", "Disk usage")
        self.cache_mgr.print_statistics()
    
    def clear_cache(self):
        """Clear cache."""
        print_header("🗑️  Clear cache", "Remove reusable calculation entries")
        
        console.print("\n[bold cyan]Select what to clear:[/bold cyan]")
        console.print("  1. All preparation and docking cache entries")
        console.print("  2. Preparation cache entries only")
        console.print("  3. Docking cache entries only")
        console.print("Saved poses and reports are retained.")
        console.print("  0. Cancel")
        
        choice = console.input("\n[cyan]Your choice:[/cyan] ").strip()
        
        if choice == '1':
            self.cache_mgr.clear_cache(confirm=True)
        elif choice == '2':
            self.cache_mgr.clear_ligands_cache(confirm=True)
        elif choice == '3':
            self.cache_mgr.clear_docking_cache(confirm=True)
        elif choice == '0':
            print_info("Cancel")
        else:
            print_error("Invalid choice")
    
    def project_status(self):
        """Project status."""
        print_header("ℹ️  Project status", "File and data overview")
        self.utils.print_project_status()
    

    def _save_results_to_db(self, exp_id: int, results: Dict, exhaustiveness: int):
        """Save docking results to the database."""
        smiles_dict = self.reporter.load_smiles_data()
        
        for ligand_name, proteins_data in results.items():
            smiles = next((row['smiles'] for row in proteins_data.values() if row.get('smiles')), smiles_dict.get(ligand_name, ''))
            
            descriptors = self.reporter.calculate_molecular_descriptors(smiles)
            
            ligand_dict = {
                'name': ligand_name,
                'smiles': smiles,
                'formula': descriptors.get('formula'),
                'mw': descriptors.get('mw'),
                'logp': descriptors.get('logp'),
                'tpsa': descriptors.get('tpsa'),
                'hbd': descriptors.get('hbd'),
                'hba': descriptors.get('hba'),
                'sa_score': descriptors.get('sa_score')
            }
            ligand_id = self.database.add_or_get_ligand(ligand_dict)
            
            for protein_name, data in proteins_data.items():
                protein_id = self.database.add_or_get_protein({
                    'name': protein_name,
                    'pdbqt_file': data.get('input_files', {}).get('receptor', f"{protein_name}.pdbqt")
                })
                
                delta_g = data.get('affinity')
                ki = self.calculator.calculate_ki(delta_g) if delta_g is not None else None
                pki = self.calculator.calculate_pki_from_score(delta_g) if delta_g is not None else None
                
                result_dict = {
                    **data,
                    'delta_g': delta_g,
                    'ki': ki,
                    'pki': pki,
                    'rank': data.get('mode', 1),
                    'method': data.get('spec', {}).get('options', {}).get('scoring', 'vina'),
                    'exhaustiveness': int(data.get('spec', {}).get('options', {}).get('exhaustiveness') or exhaustiveness or 8)
                }
                
                self.database.add_docking_result(exp_id, ligand_id, protein_id, result_dict)
    

    def run(self):
        print_app_header()
        actions={'1':self.docking,'2':self.convert_smiles,'3':self.view_ligands,
                 '4':self.generate_reports,'5':self.view_statistics,'6':self.export_to_zip,
                 '7':self.view_db_experiments,'8':self.generate_db_report,
                 '9':self.check_readiness,'10':self.configure_cpu,'22':self.configure_preparation,'11':self.cache_statistics,
                 '12':self.clear_cache,'13':self.project_status,'14':self.admet_report,'15':self.pareto_csv,
                 '16':self.smaa_preferences,'17':self.csv_analysis,'18':self.qsar,'19':self.configure_torch_device}
        while True:
            self.show_menu()
            choice=console.input('Your choice: ').strip()
            if choice=='0':
                return
            action=actions.get(choice)
            if action is None:
                print_error('Invalid choice. Please try again.')
                continue
            try:
                action()
            except KeyboardInterrupt:
                console.print('Operation interrupted. Completed cache entries are retained.',style='yellow')
            except Exception as error:
                self.logger.error('Operation failed: %s',error,exc_info=True)
                print_error(str(error))

