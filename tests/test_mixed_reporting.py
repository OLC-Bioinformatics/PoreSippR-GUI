"""Mixed runs must preserve barcode assignments through mapping and reporting."""

import csv
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pandas as pd
import pytest
from bs4 import BeautifulSoup


SOURCE = Path(__file__).resolve().parents[1] / 'src' / 'poresippr'
sys.path.insert(0, str(SOURCE))
import methods as reports
import main as gui
from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QLineEdit, QMainWindow, QPushButton, QTableWidget,
    QTableWidgetItem, QTextBrowser,
)


@pytest.fixture
def scheduler():
    name = 'mixed_reporting_scheduler'
    spec = importlib.util.spec_from_file_location(
        name, SOURCE / 'pipeline' / 'poresippr_incremental_dorado_scheduler.py',
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def profiles(tmp_path):
    targets = {
        'E. coli': ['uidA:test', 'QC1', 'O/O157-1-wzx/1-4',
                    'H/H7-1-fliC/1-4', 'Stx1a_1', 'Stx2a_1',
                    'eae_1', 'ehxA_1', 'aggR_1', 'aaiC_1'],
        'Listeria monocytogenes': ['lmo0202_1', 'inlJ_1'],
        'Salmonella enterica': ['O-9__test', 'fliC_g,m_1', 'fljB_1,2_1'],
    }
    result = {}
    for index, (name, targets) in enumerate(targets.items(), 1):
        reference = tmp_path / f'db{index}.fasta'
        reference.write_text(''.join(f'>{target}\nACGT\n' for target in targets))
        result[name] = (reference, targets)
    return result


def sample_result(organism, seqid, profiles):
    reference, names = profiles[organism]
    frame = pd.DataFrame([
        (name, '3', 100.0, 3.0) for name in names
    ] + [('genome_coverage', '12.34X', '', '')], columns=[
        'gene_name', 'number_of_reads_mapped',
        'target_breadth_percent', 'target_mean_depth',
    ])
    data = reports.create_data_dict(
        frame, f'{seqid}_iteration1.csv', {seqid: {'OLNID': f'OLN-{seqid}'}},
        organism, set(names),
    )
    data['Target evidence'] = reports.build_target_evidence(frame, organism, set(names))
    data['Organism'] = organism
    return data


@pytest.mark.parametrize('count', [2, 3])
def test_mix_has_one_table_per_assigned_organism(tmp_path, profiles, count):
    names = list(profiles)[-count:]
    samples = [sample_result(name, f'sample_{i}', profiles) for i, name in enumerate(names)]
    samples.append(sample_result(names[0], 'another_sample', profiles))
    output = tmp_path / 'iteration_1.html'
    tables = reports.visualize_data(pd.DataFrame(samples), output, 'Mix')
    soup = BeautifulSoup(output.read_text(), 'html.parser')
    assert len(soup.select('table.ps-table')) == count
    assert list(tables) == names
    for name, html in tables.items():
        group = BeautifulSoup(html, 'html.parser')
        table = group.select_one('table.ps-table')
        assert table['width'] == '99%'
        heading = table.select_one('thead tr:first-child th.ps-organism')
        assert heading.get_text() == name
        assert int(heading['colspan']) == len(table.select('thead tr:last-child th'))
        assert 'font-size: 17pt' in heading['style']
        rows = group.select('tbody tr')
        assert len(rows) == (2 if name == names[0] else 1)
        for other in set(names) - {name}:
            assert other not in group.get_text()
    assert not Path(str(output) + '.tmp').exists()


def test_ecoli_restores_original_columns_and_keeps_uida_in_qc(tmp_path, profiles):
    data = sample_result('E. coli', 'sample_with_underscores', profiles)
    assert data['SEQID'] == 'sample_with_underscores'
    assert data['GDCS'] == '2/2'
    output = tmp_path / 'ecoli.html'
    reports.visualize_data(pd.DataFrame([data]), output)
    soup = BeautifulSoup(output.read_text(), 'html.parser')
    assert [cell.get_text() for cell in soup.select('thead tr:last-child th')] == [
        'SEQID', 'OLN ID', 'O-Type', 'H-Type', 'stx1', 'stx2',
        'eae', 'ehxA', 'aggR', 'aaiC', 'uidA', 'GDCS', 'Coverage',
    ]
    assert len(soup.select('tbody tr')) == 1
    assert 'O157 (3)' in soup.get_text()
    row = dict(zip([cell.get_text() for cell in soup.select('thead tr:last-child th')],
                   [cell.get_text() for cell in soup.select('tbody tr td')]))
    assert row['stx1'] == row['stx2'] == row['uidA'] == '3'
    assert 'background-color: blue' in output.read_text()


def test_missing_targets_and_unknown_assignments(tmp_path, profiles):
    data = sample_result('E. coli', 'sample', profiles)
    data['Target evidence'] = reports.build_target_evidence(
        pd.DataFrame(columns=['gene_name', 'number_of_reads_mapped']),
        'E. coli', set(),
    )
    reports.visualize_data(pd.DataFrame([data]), tmp_path / 'missing.html')
    data['Organism'] = 'Unknown'
    with pytest.raises(ValueError, match='Unknown organism'):
        reports.visualize_data(pd.DataFrame([data]), tmp_path / 'bad.html', 'Mix')


@pytest.mark.parametrize('organism,ranked_targets,expected', [
    ('E. coli', [
        'O/O157-1-wzx/1-4', 'O/O26-1-wzy/1-4',
        'H/H7-1-fliC/1-4', 'H/H11-1-fliC/1-4',
    ], {'O-Type': 'O157 (12)', 'H-Type': 'H7 (12)'}),
    ('Salmonella enterica', [
        'O-9__test', 'O-4__test', 'fliC_g,m_1', 'fliC_i_1',
        'fljB_1,2_1', 'fljB_1,5_1',
    ], {'O-Type': 'O-9 (12)', 'H1': 'g,m (12)', 'H2': '1,2 (12)'}),
    ('Listeria monocytogenes', [
        'lmo0202_1', 'lmo0202_2', 'inlJ_1', 'inlJ_2',
    ], {'hly': '12', 'inlJ': '12'}),
])
def test_only_top_hit_is_displayed(tmp_path, organism, ranked_targets, expected):
    # The top breadth match has fewer mapped reads than the competing allele.
    # This verifies the display retains the existing ranking rather than sums.
    data = pd.DataFrame([
        (name, 12 if index % 2 == 0 else 90,
         99 if index % 2 == 0 else 70, 5)
        for index, name in enumerate(ranked_targets)
    ], columns=['gene_name', 'number_of_reads_mapped', 'target_breadth_percent', 'target_mean_depth'])
    result = reports.create_data_dict(data, 'sample_iteration1.csv', {'sample': {'OLNID': 'OLN'}}, organism, set(ranked_targets))
    result['Target evidence'] = reports.build_target_evidence(data, organism, set(ranked_targets))
    output = tmp_path / 'top.html'
    reports.visualize_data(pd.DataFrame([result]), output, organism)
    soup = BeautifulSoup(output.read_text(), 'html.parser')
    row = dict(zip([cell.get_text() for cell in soup.select('thead tr:last-child th')],
                   [cell.get_text() for cell in soup.select('tbody td')]))
    for column, value in expected.items():
        assert row[column] == value


def write_csv(path, fields, rows):
    with path.open('w', newline='') as handle:
        writer = csv.DictWriter(handle, fields)
        writer.writeheader()
        writer.writerows(rows)


def test_mapping_uses_each_barcodes_reference_and_genome_size(tmp_path, profiles, scheduler, monkeypatch):
    rows = []
    for barcode, (organism, (reference, _)) in enumerate(profiles.items(), 1):
        rows.append({
            'Barcode': barcode, 'SEQID': f'sample{barcode}', 'OLNID': f'OLN{barcode}',
            'Organism': organism, 'Reference': reference,
            'GenomeSize': reports.ORGANISM_DEFAULTS[organism][0],
        })
    metadata = tmp_path / 'metadata.csv'
    write_csv(metadata, list(rows[0]), rows)
    mapping = scheduler.load_metadata(path=metadata)
    fastq = tmp_path / 'test.fastq'
    fastq.write_text('@read\nACGT\n+\nIIII\n')
    monkeypatch.setattr(scheduler, 'cumulative_fastq_files', lambda **kwargs: [fastq])
    mapper, coverage = Mock(), Mock()
    monkeypatch.setattr(scheduler, 'run_mapping_pipeline', mapper)
    monkeypatch.setattr(scheduler, 'write_coverage_csv', coverage)
    run = scheduler.RunConfiguration(
        'run', rows[0]['Reference'], tmp_path, tmp_path / 'out',
        'SQK-RBK114-24', (1, 2, 3), 'Mix',
    )
    args = SimpleNamespace(minimap2='minimap2', samtools='samtools', mapping_threads=1,
                           genome_size=5_000_000, keep_mapping_bam=True)
    outputs = scheduler.process_mapping(
        runtime=scheduler.SchedulerRuntime(), run=run, metadata=mapping,
        retained_root=tmp_path, iteration=1, args=args,
    )
    assert len(outputs) == 3
    assert [call.kwargs['reference'] for call in mapper.call_args_list] == [row['Reference'] for row in rows]
    assert [call.kwargs['genome_size'] for call in coverage.call_args_list] == [5_000_000, 3_000_000, 5_000_000]


@pytest.mark.parametrize('missing', ['Organism', 'Reference', 'GenomeSize'])
def test_mixed_scheduler_rejects_unassigned_barcodes_before_basecalling(tmp_path, profiles, scheduler, monkeypatch, missing):
    reference = profiles['E. coli'][0]
    row = {'Barcode': 1, 'SEQID': 'sample', 'OLNID': 'OLN',
           'Organism': 'E. coli', 'Reference': reference, 'GenomeSize': 5_000_000}
    row.pop(missing)
    metadata = tmp_path / 'metadata.csv'
    write_csv(metadata, list(row), [row])
    config = tmp_path / 'input.csv'
    config_row = {'reference': reference, 'pod5_dir': tmp_path, 'output_dir': tmp_path / 'out',
                  'barcode': 'SQK-RBK114-24', 'barcode_values': '1', 'organism': 'Mix'}
    write_csv(config, list(config_row), [config_row])
    monkeypatch.setattr(scheduler, 'parse_arguments', lambda _: SimpleNamespace(
        metadata_csv_path=metadata, csv_file_path=config, log_level='INFO'))
    monkeypatch.setattr(scheduler.signal, 'signal', Mock())
    launch = Mock()
    monkeypatch.setattr(scheduler, 'run_command', launch)
    with pytest.raises(ValueError, match='Mix requires'):
        scheduler.main([])
    launch.assert_not_called()


def test_metadata_rejects_sample_ids_that_would_overwrite_each_other(tmp_path, scheduler):
    path = tmp_path / 'metadata.csv'
    write_csv(path, ['Barcode', 'SEQID', 'OLNID'], [
        {'Barcode': 1, 'SEQID': 'sample a', 'OLNID': 'OLN1'},
        {'Barcode': 2, 'SEQID': 'sample_a', 'OLNID': 'OLN2'},
    ])
    with pytest.raises(ValueError, match='unique output names'):
        scheduler.load_metadata(path=path)


@pytest.mark.parametrize('mode', ['finished', 'streaming', 'older_iteration'])
def test_final_csvs_are_drained_and_pdfs_are_separate(tmp_path, profiles, monkeypatch, mode):
    rows = []
    results = tmp_path / 'results'
    results.mkdir()
    for barcode, (organism, (reference, targets)) in enumerate(profiles.items(), 1):
        seqid = f'sample_{barcode}'
        rows.append({'Barcode': barcode, 'SEQID': seqid, 'OLNID': f'OLN{barcode}',
                     'Organism': organism, 'Reference': reference,
                     'GenomeSize': reports.ORGANISM_DEFAULTS[organism][0]})
        data = pd.DataFrame([(target, 3, 100, 3) for target in targets] + [
            ('genome_coverage', '12X', '', ''),
        ], columns=['gene_name', 'number_of_reads_mapped', 'target_breadth_percent',
                    'target_mean_depth'])
        data.to_csv(results / f'{seqid}_iteration1.csv', index=False)
        if mode == 'older_iteration':
            data.loc[data['gene_name'] == 'genome_coverage', 'number_of_reads_mapped'] = '24X'
            data.to_csv(results / f'{seqid}_iteration2.csv', index=False)
    metadata = tmp_path / 'metadata.csv'
    write_csv(metadata, list(rows[0]), rows)
    config = tmp_path / 'input.csv'
    fields = {'reference': rows[0]['Reference'], 'barcode_values': '01,02,03',
              'organism': 'Mix', 'genome_size': ''}
    write_csv(config, list(fields), [fields])
    tick = [0]
    def sleep(_):
        tick[0] += 1
    def poll():
        return 0 if mode == 'finished' or tick[0] >= 4 else None
    process = SimpleNamespace(stdout=io.StringIO(), stderr=io.StringIO(),
                              pid=1, returncode=0, poll=poll)
    monkeypatch.setattr(reports.subprocess, 'Popen', Mock(return_value=process))
    monkeypatch.setattr(reports, 'sleep', sleep)
    paths = sorted(str(path) for path in results.glob('*.csv'))
    monkeypatch.setattr(reports, 'glob', lambda _: paths[:min(tick[0], 3)] if mode == 'streaming' else paths)
    monkeypatch.setattr(reports, 'wait_for_stable_file', lambda path:
                        not (mode == 'older_iteration' and tick[0] == 1
                             and path.endswith('sample_3_iteration1.csv')))
    captured = []
    def pdf(**kwargs):
        captured.append((kwargs, Path(kwargs['html_file_path']).read_text()))
    monkeypatch.setattr(reports, 'create_pdf_report', pdf)
    reports.main(str(tmp_path / 'output'), str(tmp_path / 'images'), str(tmp_path),
                 SimpleNamespace(value=False), str(config), str(metadata), run_name='MIN-test')
    assert len(captured) == (5 if mode == 'older_iteration' else 3)
    assert len({kwargs['run_name'] for kwargs, _ in captured}) == 3
    for kwargs, html in captured:
        assert kwargs['num_strains'] == 1
        assert len(BeautifulSoup(html, 'html.parser').select('table')) == 1
        for other in set(profiles) - {kwargs['organism']}:
            assert other not in BeautifulSoup(html, 'html.parser').get_text()
    assert len(BeautifulSoup((tmp_path / 'images' / 'iteration_1.html').read_text(), 'html.parser').select('table')) == 3
    if mode == 'older_iteration':
        salmonella = [html for kwargs, html in captured if kwargs['organism'] == 'Salmonella enterica']
        assert len(salmonella) == 1
        assert '24.00' in salmonella[0]


@pytest.fixture(scope='module')
def application():
    app = QApplication.instance() or QApplication([])
    yield app


class SafeWindow(QMainWindow):
    """Exercise UI methods without the real constructor or process cleanup."""
    get_images = staticmethod(gui.MainWindow.get_images)
    add_html_to_gui = gui.MainWindow.add_html_to_gui
    refresh_reports = gui.MainWindow.refresh_reports
    update_page_label = gui.MainWindow.update_page_label
    update_button_states = gui.MainWindow.update_button_states

    def __init__(self):
        super().__init__()
        self.user_interface = gui.Ui_MainWindow()
        self.user_interface.setupUi(self)
        self.user_interface.frame_4.setMinimumHeight(0)
        self.image_path = None


def test_gui_refreshes_existing_page_when_another_group_arrives(tmp_path, profiles, application):
    window = SafeWindow()
    window.image_path = str(tmp_path)
    output = tmp_path / 'iteration_1.html'
    samples = [sample_result('E. coli', 'sample1', profiles)]
    reports.visualize_data(pd.DataFrame(samples), output, 'Mix')
    window.refresh_reports()
    count = window.user_interface.progress_widget.count()
    samples.append(sample_result('Listeria monocytogenes', 'sample2', profiles))
    reports.visualize_data(pd.DataFrame(samples), output, 'Mix')
    window.refresh_reports()
    assert window.user_interface.progress_widget.count() == count
    browser = window.user_interface.progress_widget.findChild(QTextBrowser)
    assert 'E. coli' in browser.toPlainText()
    assert 'Listeria monocytogenes' in browser.toPlainText()
    window.close()


def test_new_iterations_update_one_page_without_resetting_scroll(tmp_path, profiles, application):
    window = SafeWindow()
    window.resize(1000, 720)
    window.user_interface.stackedWidget.setCurrentWidget(window.user_interface.run_page)
    window.image_path = str(tmp_path)
    base = sample_result('E. coli', 'sample', profiles)
    samples = [dict(base, SEQID=f'sample{i}') for i in range(30)]
    first = tmp_path / 'iteration_1.html'
    reports.visualize_data(pd.DataFrame(samples), first)
    window.refresh_reports()
    window.show()
    application.processEvents()
    browser = window.user_interface.progress_widget.findChild(QTextBrowser)
    assert browser.verticalScrollBar().maximum() > 150
    browser.verticalScrollBar().setValue(150)
    second = tmp_path / 'iteration_2.html'
    reports.visualize_data(pd.DataFrame(samples), second)
    window.refresh_reports()
    application.processEvents()
    assert window.user_interface.progress_widget.count() == 1
    assert window.user_interface.progress_widget.findChild(QTextBrowser) is browser
    assert browser.property('report_path') == str(second)
    assert browser.verticalScrollBar().value() == 150
    assert window.user_interface.pageLabel.text() == 'Iteration 2'
    assert not window.user_interface.left_button.isEnabled()
    assert not window.user_interface.right_button.isEnabled()
    # An older snapshot changing later must not replace the current display.
    reports.visualize_data(pd.DataFrame([dict(base, SEQID='old-result')]), first)
    window.refresh_reports()
    assert browser.property('report_path') == str(second)
    assert 'old-result' not in browser.toPlainText()
    window.close()


def test_report_refresh_after_previous_run_pages_are_removed(tmp_path, profiles, application):
    window = SafeWindow()
    window.image_path = str(tmp_path)
    sample = sample_result('E. coli', 'old_sample', profiles)
    reports.visualize_data(pd.DataFrame([sample]), tmp_path / 'iteration_1.html')
    window.refresh_reports()
    old_page = window.user_interface.progress_widget.currentWidget()
    old_browser = old_page.findChild(QTextBrowser)
    window.user_interface.progress_widget.removeWidget(old_page)
    reports.visualize_data(pd.DataFrame([dict(sample, SEQID='new_sample')]),
                           tmp_path / 'iteration_2.html')
    window.refresh_reports()
    assert window.user_interface.progress_widget.count() == 1
    browser = window.user_interface.progress_widget.currentWidget().findChild(QTextBrowser)
    assert browser is not old_browser
    assert 'new_sample' in browser.toPlainText()
    window.close()


def test_partial_next_iteration_does_not_hide_existing_organism_tables(tmp_path, profiles, application, monkeypatch):
    window = SafeWindow()
    window.image_path = str(tmp_path)
    samples = [sample_result(name, f'sample{i}', profiles) for i, name in enumerate(profiles)]
    first, second = tmp_path / 'iteration_1.html', tmp_path / 'iteration_2.html'
    reports.visualize_data(pd.DataFrame(samples), first, 'Mix')
    window.refresh_reports()
    browser = window.user_interface.progress_widget.currentWidget().findChild(QTextBrowser)
    reports.visualize_data(pd.DataFrame([samples[0]]), second, 'Mix')
    window.refresh_reports()
    assert browser.property('report_path') == str(first)
    assert all(name in browser.toPlainText() for name in profiles)
    read = Mock(wraps=open)
    monkeypatch.setattr(gui, 'open', read, raising=False)
    window.refresh_reports()
    read.assert_not_called()
    reports.visualize_data(pd.DataFrame(samples), second, 'Mix')
    window.refresh_reports()
    assert browser.property('report_path') == str(second)
    assert window.user_interface.progress_widget.count() == 1
    assert all(name in browser.toPlainText() for name in profiles)
    window.close()


def test_gui_requires_and_saves_barcode_organisms(tmp_path, profiles, application, monkeypatch):
    table = QTableWidget(3, 4)
    names = list(profiles)
    owner = SimpleNamespace(organism='Mix', selected_barcodes=['01', '02', '03'],
                            reference_files={name: str(value[0]) for name, value in profiles.items()})
    warning = Mock()
    monkeypatch.setattr(gui.CustomMessageBox, 'warning', warning)
    for row, name in enumerate(names):
        for column, value in enumerate((f'{row+1:02}', f'2026-MIN-{row+1:04}', f'OLN{row+1}')):
            table.setItem(row, column, QTableWidgetItem(value))
        combo = QComboBox()
        combo.addItem('Select organism')
        combo.addItems(names)
        table.setCellWidget(row, 3, combo)
    assert not gui.MainWindow.validate_seqid_entries(owner, table)
    for row, name in enumerate(names):
        table.cellWidget(row, 3).setCurrentText(name)
    assert gui.MainWindow.validate_seqid_entries(owner, table)
    assert [entry['GenomeSize'] for entry in owner.sequence_info] == [5_000_000, 3_000_000, 5_000_000]
    assert [entry['Reference'] for entry in owner.sequence_info] == [str(profiles[name][0]) for name in names]
    owner.working_dir = str(tmp_path)
    owner.create_input_csv = Mock()
    gui.MainWindow.write_metadata_table(owner)
    saved = list(csv.DictReader(open(owner.metadata_file)))
    assert [row['Organism'] for row in saved] == names
    assert [row['Barcode'] for row in saved] == ['01', '02', '03']
    owner.create_input_csv.assert_called_once()


def test_configuration_exposes_mix_and_separate_databases(profiles, application):
    window = SafeWindow()
    window.organism = None
    window.reference_file = None
    window.reference_files = {name: str(value[0]) for name, value in profiles.items()}
    window.selected_barcodes = ['01', '02']
    window.lab_name = window.barcode_kit = window.run_name = None
    observed = []
    def inspect():
        dialog = application.activeModalWidget()
        try:
            combo = next(combo for combo in dialog.findChildren(QComboBox) if combo.findText('Mix') >= 0)
            combo.setCurrentText('Mix')
            assert combo.currentData() is None
            from PySide6.QtWidgets import QPushButton
            buttons = dialog.findChildren(QPushButton)
            for reference, _ in profiles.values():
                assert any(button.text() == reference.name and button.isVisible() for button in buttons)
            observed.append(True)
        finally:
            dialog.reject()
    QTimer.singleShot(0, inspect)
    gui.MainWindow.configure_run(window)
    assert observed
    window.close()


def test_sequence_dialog_restores_organism_assignments(tmp_path, profiles, application):
    window = SafeWindow()
    window.organism = 'Mix'
    window.working_dir = str(tmp_path)
    window.selected_barcodes = ['01', '02']
    window.screen_size = application.primaryScreen().availableGeometry()
    write_csv(tmp_path / 'metadata.csv', ['Barcode', 'SEQID', 'OLNID', 'Organism'], [
        {'Barcode': '01', 'SEQID': '2026-MIN-0001', 'OLNID': 'OLN1', 'Organism': 'E. coli'},
        {'Barcode': '02', 'SEQID': '2026-MIN-0002', 'OLNID': 'OLN2', 'Organism': 'Listeria monocytogenes'},
    ])
    observed = []
    def inspect():
        dialog = application.activeModalWidget()
        try:
            table = dialog.findChild(QTableWidget)
            assert table.columnCount() == 4
            assert table.cellWidget(0, 3).currentText() == 'E. coli'
            assert table.cellWidget(1, 3).currentText() == 'Listeria monocytogenes'
            assert not table.item(0, 0).flags() & Qt.ItemIsEditable
            observed.append(True)
        finally:
            dialog.reject()
    QTimer.singleShot(0, inspect)
    gui.MainWindow.run_info(window)
    assert observed
    window.close()


def test_group_pdfs_use_original_layout_without_other_organisms(tmp_path, profiles):
    samples = [sample_result(name, f'sample{i}', profiles) for i, name in enumerate(profiles)]
    group_html = reports.visualize_data(pd.DataFrame(samples), tmp_path / 'all.html', 'Mix')
    sources = []
    for index, (name, html) in enumerate(group_html.items()):
        source = tmp_path / f'group{index}.html'
        source.write_text(html)
        sources.append(str(source))
        reports.create_pdf_report(source, 'OLC', 1, str(tmp_path), f'group{index}', 'test', name)
        assert (tmp_path / f'group{index}_report.pdf').read_bytes().startswith(b'%PDF')
        assert not (tmp_path / f'group{index}_temp.html').exists()
    # Like the application, run WeasyPrint outside the Qt process: their
    # native font libraries can conflict when loaded into one interpreter.
    inspect = '''
import json, sys
from weasyprint import HTML
results = []
for source in sys.argv[1:]:
    document = HTML(filename=source).render()
    fits = all(
        box.position_x + box.width <= page.width
        for page in document.pages for box in page._page_box.descendants()
        if getattr(box, 'element_tag', '') == 'table'
        and box.element.get('class') == 'ps-table'
    )
    results.append({'fits': fits, 'landscape': document.pages[0].width > document.pages[0].height})
print(json.dumps(results))
'''
    result = subprocess.run([sys.executable, '-c', inspect, *sources],
                            check=True, capture_output=True, text=True)
    assert all(item['fits'] and item['landscape'] for item in json.loads(result.stdout))


def test_original_style_fits_gui(tmp_path, profiles, application):
    window = SafeWindow()
    window.resize(1000, 720)
    window.user_interface.stackedWidget.setCurrentWidget(window.user_interface.run_page)
    window.image_path = str(tmp_path)
    samples = [sample_result(name, f'sample{i}', profiles) for i, name in enumerate(profiles)]
    reports.visualize_data(pd.DataFrame(samples), tmp_path / 'iteration_1.html', 'Mix')
    window.refresh_reports()
    window.show()
    application.processEvents()
    browser = window.user_interface.progress_widget.findChild(QTextBrowser)
    assert browser.horizontalScrollBar().maximum() == 0
    window.close()


def test_pod5_browse_keeps_selection_and_passes_it_to_validation(tmp_path, profiles, application, monkeypatch):
    window = SafeWindow()
    window.organism = 'Mix'
    window.reference_file = None
    window.reference_files = {name: str(value[0]) for name, value in profiles.items()}
    window.selected_barcodes = ['01']
    window.lab_name = window.barcode_kit = window.run_name = None
    window.pod5_folder_override = str(tmp_path / 'previous')
    window.validate_and_close = Mock()
    selected = str(tmp_path)
    monkeypatch.setattr(gui.QFileDialog, 'getExistingDirectory', Mock(side_effect=[selected, '']))
    observed = []
    def inspect():
        dialog = application.activeModalWidget()
        try:
            field = next(widget for widget in dialog.findChildren(QLineEdit)
                         if 'MinKNOW run automatically' in widget.placeholderText())
            assert field.text() == window.pod5_folder_override
            browse = next(button for button in dialog.findChildren(QPushButton) if button.text() == 'Browse')
            browse.click()
            assert field.text() == selected
            browse.click()
            assert field.text() == selected
            next(button for button in dialog.findChildren(QPushButton) if button.text() == 'Validate').click()
            assert window.validate_and_close.call_args.kwargs['pod5_folder_input'] is field
            observed.append(True)
        finally:
            dialog.reject()
    QTimer.singleShot(0, inspect)
    gui.MainWindow.configure_run(window)
    assert observed
    window.close()


@pytest.mark.parametrize('mode', ['selected_empty_folder', 'missing_folder', 'automatic', 'no_acquisition'])
def test_pod5_folder_validation_and_saved_input(tmp_path, profiles, application, monkeypatch, mode):
    run_name = 'MIN-20261109'
    draft = tmp_path / run_name / 'analysis_draft'
    draft.mkdir(parents=True)
    selected = tmp_path / 'POD5 input with spaces'
    selected.mkdir()
    path = str(selected) if mode == 'selected_empty_folder' else (
        str(tmp_path / 'missing') if mode == 'missing_folder' else ''
    )
    owner = SimpleNamespace(
        reference_file=str(profiles['E. coli'][0]), configuration_file=str(draft / 'input.csv'),
        worker=None, user_interface=Mock(),
    )
    owner.create_input_csv = lambda: gui.MainWindow.create_input_csv(owner)
    messages = Mock()
    monkeypatch.setattr(gui, 'CustomMessageBox', messages)
    if mode in ('automatic', 'no_acquisition'):
        directory = f'/var/lib/minknow/data/{run_name}/no_sample_id'
        original = gui.os.path.isdir
        monkeypatch.setattr(gui.os.path, 'isdir', lambda value:
                            True if value == directory else original(value))
        monkeypatch.setattr(gui, 'glob', lambda _: [] if mode == 'no_acquisition' else [directory + '/acquisition/'])
    dialog = Mock()
    gui.MainWindow.validate_and_close(
        owner, window_dialog=dialog,
        run_name_input=SimpleNamespace(text=lambda: run_name),
        barcode_kit_input=SimpleNamespace(currentText=lambda: 'SQK-RBK114-24'),
        barcode_list_widget=SimpleNamespace(selectedItems=lambda: [SimpleNamespace(text=lambda: '01')]),
        lab_name_dropdown=SimpleNamespace(currentText=lambda: 'OLC'),
        organism_dropdown=SimpleNamespace(currentText=lambda: 'E. coli', currentData=lambda: 5_000_000),
        pod5_folder_input=SimpleNamespace(text=lambda: path),
    )
    assert owner.pod5_folder_override == path
    if mode in ('missing_folder', 'no_acquisition'):
        messages.warning.assert_called_once()
        dialog.accept.assert_not_called()
    else:
        messages.warning.assert_not_called()
        dialog.accept.assert_called_once()
        expected = str(selected) if path else directory + '/acquisition/pod5'
        with open(owner.configuration_file) as handle:
            assert list(csv.DictReader(handle))[0]['pod5_dir'] == expected
