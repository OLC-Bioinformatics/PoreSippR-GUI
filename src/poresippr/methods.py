#!/usr/env/python

"""
Methods for the PoreSippr-GUI
"""

# Standard imports
import argparse
import base64
from collections import defaultdict
import csv
from datetime import datetime
from glob import glob
from html import escape # for escaping HTML special characters
import multiprocessing
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from time import sleep

# Third-party imports
from Bio import SeqIO
from bs4 import BeautifulSoup
from jinja2 import (
    Environment,
    FileSystemLoader
)
import pandas as pd

# Local imports
from version import __version__


# The GUI assigns these sizes automatically and users only choose the organism.
# When the Listeria/Salmonella databases are ready, put the finished FASTAs in
# references/. Keep these filenames, or update the matching filename below.
# The number is the estimated organism genome size, not the FASTA file size.
# Check the Reference saved for each barcode when configuring the next run.
# Use a fresh analysis output folder after changing the database or report
# rules; old CSVs and processed-file records do not get rebuilt by these edits.
# The other places to update are build_target_evidence(), create_data_dict()
# and visualize_data() below. Adding a FASTA record alone adds no report column.
ORGANISM_DEFAULTS = {
    "E. coli": (5_000_000, "EColi_DB.fasta"),
    "Listeria monocytogenes": (3_000_000, "Listeria_DB.fasta"),
    "Salmonella enterica": (5_000_000, "Salmonella_DB.fasta"),
}


def determine_script_path():
    """
    Determine the base path of the current Python file or executable.
    """
    # Attempt to determine the script path using __file__
    # Look for cfia.jpg in the images folder after reorganizing the files.
    script_path = os.path.join(
    	os.path.dirname(os.path.abspath(__file__)), 'resources'
    )
    image_path = os.path.join(script_path,  'images','cfia.jpg')

    if not os.path.exists(image_path):
        # If the image file does not exist, attempt to determine the script
        # path using sys.executable
        script_path = os.path.dirname(sys.executable)
        image_path = os.path.join(script_path, 'cfia.jpg')

        if not os.path.exists(image_path):
            # changed from SystemExit to RuntimeError to allow tracing back the error origin easily
            raise RuntimeError('Cannot determine path')

    return script_path


def read_csv_file(file_path):
    """
    This function reads a CSV file and returns a pandas DataFrame.

    Parameters:
    file_path (str): The path to the CSV file.

    Returns:
    pd.DataFrame: The DataFrame containing the CSV data.
    """
    df = pd.read_csv(file_path)
    return df


def parse_dataframe(df):
    """
    This function parses a DataFrame and returns a dictionary where the keys
    are the column headers and the values are the values in the first row.

    Parameters:
    df (pd.DataFrame): The DataFrame to parse.

    Returns:
    dict: A dictionary where the keys are the column headers and the values
    are the values in the first row.

    Raises:
    ValueError: If the DataFrame is empty.
    """
    if df.empty:
        raise ValueError("The DataFrame is empty")

    # Get the first row of the DataFrame
    first_row = df.iloc[0]

    # Convert the first row to a dictionary
    data_dict = first_row.to_dict()

    return data_dict


def validate_headers(data_dict):
    """
    This function checks if all necessary headers are present in the dictionary

    Parameters:
    data_dict (dict): The dictionary to validate.

    Returns:
    str: A string containing all missing headers if any are missing,
    None otherwise.
    """
    necessary_headers = [
        "reference",
        "fast5_dir",
        "output_dir",
        "config",
        "barcode",
        "barcode_values"
    ]

    missing_headers = [
        header for header in necessary_headers if header not in data_dict
    ]

    if missing_headers:
        if len(missing_headers) == 1:
            return f"Missing necessary header: {', '.join(missing_headers)}"
        return f"Missing necessary headers: {', '.join(missing_headers)}"

    return None


def is_valid_fasta(file_path):
    """
    This function checks if a file is a valid FASTA file.

    Parameters:
        file_path (str): The path to the file to check.
    """
    try:
        # Attempt to parse the file as FASTA
        records = list(SeqIO.parse(file_path, "fasta"))
        # Check if there is at least one record
        if len(records) > 0:
            return True
        return False
    except Exception as e:
        # If parsing fails, the file is not a valid FASTA file
        print(f"Error parsing file: {e}")
        return False


def get_sorted_barcode_values(data_dict):
    """
    Extracts and sorts the barcode values from the provided data dictionary,
    maintaining their original string format with leading zeros.

    Parameters:
    data_dict (dict): The dictionary containing the key 'barcode_values' with
        a string of comma-separated values or a single value.

    Returns:
    list: A sorted list of barcode values, maintaining their original string
        format with leading zeros.
    """
    # Extract the barcode values string from the data dictionary and ensure
    # it's a string
    barcode_values_str = str(data_dict.get('barcode_values', ''))

    # Return an empty list if barcode_values_str is empty
    if not barcode_values_str:
        return []

    # Split the string into a list based on commas
    barcode_values_list = barcode_values_str.split(',')

    # Sort the list of strings based on their integer value
    sorted_barcode_values = sorted(barcode_values_list, key=lambda x: int(x))

    # Format each element to ensure leading zeros are preserved
    formatted_barcode_values = [x.zfill(2) for x in sorted_barcode_values]

    return formatted_barcode_values


def validate_file_exists(file_path, header):
    """
    This function checks if a file exists at the given path.

    Parameters:
    file_path (str): The path to the file.
    header (str): The header associated with the file path.

    Returns:
    str: An error message if the file does not exist, None otherwise.
    """
    if not os.path.isfile(file_path):
        return f"Could not locate {header} file: {file_path}"
    return None


def validate_or_create_directory(directory_path, header):
    """
    This function checks if a directory exists at the given path. If the
    directory does not exist, it attempts to create it.

    Parameters:
    directory_path (str): The path to the directory.
    header (str): The header associated with the directory path.

    Returns:
    str: An error message if the directory does not exist and cannot be
    created, None otherwise.
    """
    if not os.path.isdir(directory_path):
        try:
            os.makedirs(directory_path)
        except Exception as exc:
            return (
                f"Could not create {header} directory at {directory_path}. "
                f"Error: {str(exc)}"
            )
    return None


def validate_data_dict(data_dict):
    """
    This function validates the values in the data_dict dictionary.

    Parameters:
    data_dict (dict): The dictionary to validate.

    Returns:
    str: A string containing all error messages if any values are not valid,
        None otherwise.
    """
    errors = []

    error = validate_file_exists(
        file_path=data_dict["reference"],
        header="reference"
    )
    if error:
        errors.append(error)

    error = validate_file_exists(
        file_path=data_dict["config"],
        header="config"
    )
    if error:
        errors.append(error)

    error = validate_or_create_directory(
        directory_path=data_dict["fast5_dir"],
        header="fast5_dir"
    )
    if error:
        errors.append(error)

    error = validate_or_create_directory(
        directory_path=data_dict["output_dir"],
        header="output_dir"
    )
    if error:
        errors.append(error)

    if errors:
        return "\n".join(errors)

    return None


def get_csv_files_by_iteration(folder_path):
    """
    Get all CSV files in the specified folder and group them by iteration.

    Parameters:
    folder_path (str): The path to the folder.

    Returns:
    dict: A dictionary where the keys are iteration numbers and the values are
        lists of CSV file paths.
    """
    # Get all CSV files in the folder
    csv_files = glob(os.path.join(folder_path, '*.csv'))

    # Remove any files with the word "barcode" in the name
    csv_files = [
        csv_file for csv_file in csv_files if 'barcode'not in os.path.basename(
            csv_file
        )
    ]

    # Initialize a dictionary to store the CSV files grouped by iteration
    csv_files_by_iteration = defaultdict(list)

    # Regular expression to extract the iteration number from the file name
    regex = re.compile(r'iteration(\d+)\.csv$')

    # Group the CSV files by iteration
    for csv_file in csv_files:
        match = regex.search(csv_file)
        if match:
            iteration = int(match.group(1))
            csv_files_by_iteration[iteration].append(csv_file)

    return csv_files_by_iteration


def parse_csv_file(csv_file):
    """
    Parse a CSV file into a pandas DataFrame.

    Parameters:
    csv_file (str): The path to the CSV file.

    Returns:
    pd.DataFrame: The DataFrame containing the CSV data.
    """
    df = pd.read_csv(csv_file)
    return df


def build_target_evidence(df, organism, reference_ids):
    """Keep one reference's measurements together for each target."""
    # Notes for adding genes when the Listeria/Salmonella DBs are complete:
    # The mapper uses the full selected FASTA. These rules only choose which
    # targets are shown in the report, so this is not a list of everything mapped.
    # 1. Look at the IDs in the finished database, for example, from the repo root:
    #      rg '^>' references/Listeria_DB.fasta
    #      rg -i '^>inlA_' references/Listeria_DB.fasta
    #      rg -i '^>invA_' references/Salmonella_DB.fasta
    #    Change the filename/gene for Salmonella or another marker. The ID is the
    #    text after '>' up to the first whitespace; the rest is a description.
    #    Searching names does not search DNA. If no name matches, check the source
    #    annotation before assuming the gene is missing or renaming a record.
    # 2. Add the agreed reference sequences with unique FASTA IDs if they are
    #    missing. Pick the virulence/QC panel with the lab, not from a name match.
    # 3. Add a rule under the correct organism. For example, IF the new Listeria
    #    DB contains IDs like >inlA_1, the rule would be:
    #      ('inlA', r'^inlA_', None),
    #    The tuple is (report group, ID search pattern, optional candidate pattern).
    #    The display name can differ from the ID: 'hly' currently matches lmo0202_.
    #    '^' means the start of the ID, and matching ignores upper/lower case.
    #    None keeps the group name; a candidate pattern needs a capture group
    #    for allele/type labels (see the existing Salmonella rules).
    # 4. Add the SAME group name, e.g. 'inlA', to that organism's columns in
    #    visualize_data(). A rule alone will not add a column to the summary.
    # GDCS-only markers are counted in create_data_dict(); they do not need a
    # separate rule or column each unless individual results are also wanted.
    # Keep the ranking below: reads, breadth and depth must describe the same
    # reference hit. An added gene column shows the selected hit's read count;
    # it does not add counts from all alleles or make a validated presence call.
    rules = {
        'E. coli': [
            # Group reference alleles by antigen label so typing can be
            # summarised without treating every allele as a separate type.
            ('O-type', r'^O/', r'^O/(.+?)-\d+-'),
            ('H-type', r'^H/', r'^H/(.+?)-\d+-'),
        ] + [
            (name, name, None)
            for name in (
                'stx1', 'stx2', 'eae', 'ehxA', 'aggR', 'aaiC', 'uidA'
            )
        ],
        'Listeria monocytogenes': [
            ('hly', r'^lmo0202_', None),
            ('inlJ', r'^inlJ_', None),
        ],
        'Salmonella enterica': [
            ('O targets', r'^O[-:]', r'^(O[-:].*?)__'),
            ('fliC', r'^fliC_', r'^(fliC_[^_]+)'),
            ('fljB', r'^fljB_', r'^(fljB_[^_]+)'),
        ],
    }

    if organism not in rules:
        raise ValueError(
            f'No report rules are configured for {organism}.'
        )

    columns = [
        'gene_name', 'number_of_reads_mapped',
        'target_breadth_percent', 'target_mean_depth',
    ]
    data = df.reindex(columns=columns).copy()

    # Older CSVs may have read counts but no breadth or depth.
    # Missing measurements stay unknown instead of becoming zero.
    for column in columns[1:]:
        data[column] = pd.to_numeric(data[column], errors='coerce')

    cutoff = 2 if organism == 'E. coli' else 1
    evidence = []

    for label, pattern, candidate_pattern in rules[organism]:
        available = any(
            re.search(pattern, name, re.IGNORECASE)
            for name in reference_ids
        )

        hits = data.loc[
            data['gene_name'].str.contains(
                pattern, case=False, na=False
            )
            & (data['number_of_reads_mapped'] > 0)
        ].copy()

        if hits.empty:
            # A missing database target differs from zero mapped reads.
            evidence.append({
                'Group': label,
                'Target': (
                    label if available
                    else f'{label} (not in database)'
                ),
                'Target covered': float('nan'),
                'Mean depth': float('nan'),
                'Mapped reads': 0 if available else float('nan'),
                'Reference': '',
            })
            continue

        hits['Target'] = label

        if candidate_pattern:
            # Keep Salmonella candidate names, but remove strain details.
            hits['Target'] = (
                hits['gene_name'].str.extract(candidate_pattern)[0]
                .fillna(hits['gene_name'])
                .str.replace('_', ' ', regex=False)
            )

        # Prefer references meeting the existing read cutoff.
        # Then choose by breadth, depth and read count, in that order.
        hits['cutoff_met'] = (
            hits['number_of_reads_mapped'] >= cutoff
        )
        hits = hits.sort_values(
            [
                'cutoff_met', 'target_breadth_percent',
                'target_mean_depth', 'number_of_reads_mapped',
                'gene_name',
            ],
            ascending=[False, False, False, False, True],
            na_position='last',
        ).drop_duplicates('Target')

        # All measurements below come from the same reference row.
        for _, row in hits.iterrows():
            evidence.append({
                'Group': label,
                'Target': row['Target'],
                'Target covered': row['target_breadth_percent'],
                'Mean depth': row['target_mean_depth'],
                'Mapped reads': int(row['number_of_reads_mapped']),
                'Reference': row['gene_name'],
            })

    return evidence

def create_data_dict(df, csv_file, metadata_dict, organism="E. coli",
                     reference_ids=None):
    """
    Create the sample information used by the shared report.

    Parameters:
    df (pd.DataFrame): The DataFrame to parse.
    csv_file (str): The path to the CSV file.
    metadata_dict (dict): A dictionary containing links for seqid:olnid:barcode
    reference_ids (set): Names in the selected FASTA, used to count all
    expected GDCS references, including those without any mapped reads.

    Returns:
    dict: Sample identifiers, estimated coverage, and available QC fields.
    Gene and typing results are added separately as Target evidence.
    """
    # Remove 'X' from 'number_of_reads_mapped' values and convert to numeric
    df['number_of_reads_mapped'] = pd.to_numeric(
        # changed by Amin to convert to string first to avoid errors when replacing 'X' in numeric columns
        df['number_of_reads_mapped'].astype(str).str.replace('X', ''),
        errors='coerce'
    )

    # To add GDCS for Listeria/Salmonella later, start in this branch:
    # At the moment it returns without a GDCS value, so their tables show '-'.
    # Adding QC sequences or a GDCS column alone will not calculate a result.
    # 1. Get the agreed QC marker list and read cutoff for each organism. Give
    #    these markers an explicit list of FASTA IDs or a clear QC-only prefix.
    #    If there are several alleles per marker, agree how to group them first
    #    so they do not accidentally count as several separate QC genes.
    # 2. Select the expected QC IDs from reference_ids (the whole selected DB),
    #    including targets with no reads. Check the agreed panel is represented.
    # 3. Select observed QC IDs from df using the agreed read cutoff, then count
    #    only IDs also in the expected set. Store 'observed/expected' in
    #    result['GDCS'] BEFORE the return below. Leave '-' if no QC panel exists.
    # 4. Keep virulence and antigen targets out of this count unless the agreed
    #    QC panel includes them. The E. coli exclusions below are specific to its
    #    DB; applying them to another DB could count almost every entry as GDCS.
    # The E. coli two-read rule, uidA inclusion and grey-cell thresholds should
    # only be reused for another organism if the lab has agreed those rules.
    # other organisms use their own targets instead of the E. coli rules.
    if organism != "E. coli":
        if organism not in ("Listeria monocytogenes", "Salmonella enterica"):
            raise ValueError(
                f"No report rules are configured for {organism}."
            )

        # Extract the barcode name from the CSV file name
        sample = re.sub(r'_iteration\d+\.csv$', '', os.path.basename(csv_file))

        coverage = df.loc[
            df['gene_name'] == 'genome_coverage',
            'number_of_reads_mapped'
        ]

        result = {
            'SEQID': sample,
            'OLN ID': metadata_dict[sample]['OLNID'],
            'Organism': organism,
            'Coverage': (
                round(float(coverage.iloc[0]), 2)
                if not coverage.empty else float('nan')
            ),
        }

        # Gene and typing results now come from Target evidence.
        # Keep the serogroup field because the Listeria table still reads it.
        if organism == "Listeria monocytogenes":
            result['Molecular serogroup'] = 'Not assessed'

        return result

    # Include uidA in GDCS, as required by the lab's E. coli QC panel.
    # It also keeps its own target result in the report.
    gdcs_exclusions = (
        'O/|H/|Stx|eae|ehxA|aggR|aaiC|#|genome_coverage'
    )
    gdcs_genes = df[~df['gene_name'].str.contains(
        gdcs_exclusions, case=False, na=False
    )]

    # Filter GDCS genes to only include those with at least two reads
    gdcs_genes_with_reads = \
        gdcs_genes[gdcs_genes['number_of_reads_mapped'] > 1]

    # Count expected QC entries from the complete selected database, not
    # from this CSV: samtools rows with zero mapped reads are not saved.
    # The current E. coli database has 325 QC entries, including uidA.
    # Retain the existing two-read rule; this fraction is not a new
    # validated QC pass/fail decision or a test of full marker breadth.
    gdcs_result = '-'
    if reference_ids is not None:
        expected_gdcs = {
            name for name in reference_ids
            if not re.search(gdcs_exclusions, name, re.IGNORECASE)
        }
        if expected_gdcs:
            observed_gdcs = set(gdcs_genes_with_reads['gene_name'])
            gdcs_result = (
                f"{len(observed_gdcs & expected_gdcs)}/{len(expected_gdcs)}"
            )

    # Extract the barcode name from the CSV file name
    barcode_name = re.sub(r'_iteration\d+\.csv$', '', os.path.basename(csv_file))

    # Find the genome coverage
    coverage = df[df['gene_name'].str.contains('genome_coverage')]

    # Extract the coverage value
    coverage_value = coverage['number_of_reads_mapped'].values[
        0] if not coverage.empty else 0

    # Convert the coverage value to a float and round to two decimal places
    coverage_value = round(float(coverage_value), 2)

    # Create a dictionary with the extracted information
    data_dict = {
        'SEQID': barcode_name,
        'OLN ID': metadata_dict[barcode_name]['OLNID'],
        'GDCS': gdcs_result,
        'Coverage': coverage_value  # Use the modified coverage value
    }

    return data_dict


def visualize_data(all_data_df, output_path, organism="E. coli"):
    """Write the original one-row-per-sample table, grouped by organism.

    Mix uses the same renderer for the stacked GUI tables and each PDF.
    Counts come from Target evidence; the old duplicate summaries are not
    needed. Each allele's measurements stay together when choosing a hit.
    """
    if organism not in (*ORGANISM_DEFAULTS, 'Mix'):
        raise ValueError(f'No report rules are configured for {organism}.')
    # Add new gene columns to the right organism here, in the display order.
    # The name must exactly match its Group in build_target_evidence(), e.g.
    # 'inlA' in both places. Ordinary gene columns then use the selected hit's
    # read count automatically. GDCS is already listed; calculate it in
    # create_data_dict() rather than adding a second column here.
    # For a new antigen/type column, also add its group and extraction pattern
    # to typing below. Listeria Serogroup is still 'Not assessed'; changing it
    # needs an agreed typing rule and a value for 'Molecular serogroup', not just
    # more FASTA records. Check the read cutoff here and in build_target_evidence()
    # together if the lab changes the reporting rule (currently E. coli 2, others 1).
    # These tables feed the GUI and PDF. report_template.html inserts table_html,
    # so it does not need a separate list of gene headings.
    columns = {
        'E. coli': ['SEQID', 'OLN ID', 'O-Type', 'H-Type', 'stx1', 'stx2',
                    'eae', 'ehxA', 'aggR', 'aaiC', 'uidA', 'GDCS', 'Coverage'],
        'Listeria monocytogenes': ['SEQID', 'OLN ID', 'Serogroup', 'hly',
                                  'inlJ', 'GDCS', 'Coverage'],
        'Salmonella enterica': ['SEQID', 'OLN ID', 'O-Type', 'H1', 'H2',
                                'GDCS', 'Coverage'],
    }
    typing = {
        'E. coli': {'O-Type': ('O-type', None), 'H-Type': ('H-type', None)},
        'Salmonella enterica': {
            'O-Type': ('O targets', r'^(O[-:][0-9,]+)'),
            'H1': ('fliC', r'^fliC_([^_]+)'),
            'H2': ('fljB', r'^fljB_([^_]+)'),
        },
        'Listeria monocytogenes': {},
    }
    # Restore the original grey headers, blue results and white missing cells.
    # Smaller print text lets the original wide E. coli table fit one page.
    css = """<style>
        .ps-report {font-family: Arial, sans-serif;}
        .ps-table {border-collapse: collapse; width: 99%; font-size: 12pt;}
        .ps-table th {background-color: #D3D3D3; color: black;
                      text-align: center; padding: 6px;}
        .ps-table td {border: 1px solid #ddd; padding: 6px; text-align: center;}
        .ps-table tr {break-inside: avoid;}
        .ps-table nobr {white-space: nowrap;}
        @media print {
            @page {size: A4 landscape; margin: 12mm;}
            .ps-table {font-size: 9pt;}
            .ps-table th, .ps-table td {padding: 3px;}
        }
    </style>"""
    groups = list(ORGANISM_DEFAULTS) if organism == 'Mix' else [organism]
    if organism == 'Mix':
        if 'Organism' not in all_data_df.columns:
            raise ValueError('Mix reports require an Organism for every sample.')
        invalid = set(all_data_df['Organism']) - set(ORGANISM_DEFAULTS)
        if invalid:
            raise ValueError(f'Unknown organism assignments: {invalid}')

    tables = {}
    for group in groups:
        samples = (
            all_data_df.loc[all_data_df['Organism'] == group]
            if organism == 'Mix' else all_data_df
        )
        if samples.empty:
            continue
        cutoff = 2 if group == 'E. coli' else 1
        # Qt needs the HTML width attribute to stretch a table to its browser.
        # A small gutter prevents a rounding error from adding a scrollbar.
        # Put the organism in a full-width band above the column headings.
        rows = [
            '<table class="ps-table" align="center" width="99%"><thead><tr>',
            f'<th class="ps-organism" colspan="{len(columns[group])}" '
            'style="background-color: #343b48; color: white; '
            'font-size: 17pt; font-weight: bold; padding: 8px;">'
            f'{escape(group)}</th></tr><tr>',
        ]
        rows.extend(f'<th>{escape(column)}</th>' for column in columns[group])
        rows.append('</tr></thead><tbody>')
        for _, sample in samples.iterrows():
            evidence = sample.get('Target evidence', [])
            values = {
                'SEQID': str(sample['SEQID']), 'OLN ID': str(sample['OLN ID']),
                'GDCS': sample.get('GDCS', '-'),
                'Coverage': sample.get('Coverage', float('nan')),
                'Serogroup': sample.get('Molecular serogroup', '-'),
            }
            for column in columns[group][2:]:
                if column in values:
                    continue
                if column in typing[group]:
                    target, pattern = typing[group][column]
                    values[column] = '-'
                    for hit in evidence:
                        if (hit.get('Group') != target or pd.isna(hit['Mapped reads'])
                                or hit['Mapped reads'] < cutoff):
                            continue
                        label = hit['Target']
                        if pattern:
                            match = re.search(pattern, hit['Reference'])
                            if match:
                                label = match.group(1)
                        # Evidence is already ranked by the read cutoff,
                        # breadth, depth and read count. Show its top hit only.
                        values[column] = f"{label} ({int(hit['Mapped reads'])})"
                        break
                else:
                    hit = next((hit for hit in evidence if hit.get('Group') == column), None)
                    values[column] = (
                        int(hit['Mapped reads'])
                        if hit and pd.notna(hit['Mapped reads'])
                        and hit['Mapped reads'] >= cutoff else '-'
                    )
            # The GUI uses these IDs to avoid replacing a complete view with
            # an incomplete next iteration while other barcodes are arriving.
            rows.append(f'<tr data-sample="{escape(str(sample["SEQID"]), quote=True)}">')
            for column in columns[group]:
                value = values[column]
                missing = pd.isna(value) or value in ('-', 'Not assessed')
                label = '-' if missing else (
                    f'{float(value):.2f}' if column == 'Coverage' else str(value)
                )
                background, foreground = ('white', 'black') if missing else ('blue', 'white')
                # These grey-cell thresholds belong to the original E. coli
                # report. No equivalent QC thresholds are assumed for others.
                # If new organism QC limits are agreed, add their colour rules
                # here separately instead of copying 320 or 7.5 automatically.
                if group == 'E. coli' and not missing:
                    if (column == 'GDCS' and int(label.split('/')[0]) < 320
                            or column == 'Coverage' and float(value) < 7.5):
                        background, foreground = '#D3D3D3', 'black'
                content = '<br>'.join(
                    f'<nobr>{escape(part)}</nobr>' for part in label.split('; ')
                )
                rows.append(f'<td style="background-color: {background}; color: {foreground}">{content}</td>')
            rows.append('</tr>')
        rows.append('</tbody></table>')
        tables[group] = '<div class="ps-report">' + ''.join(rows) + '</div>'

    # Publish complete HTML in one operation so GUI refreshes cannot read
    # a half-written table. Group HTML is returned for the separate PDFs.
    temporary = str(output_path) + '.tmp'
    with open(temporary, 'w', encoding='utf-8') as handle:
        handle.write(css + '<br>'.join(tables.values()))
    os.replace(temporary, output_path)
    # After changing the DB/rules, extend profiles and the reporting cases in
    # tests/test_mixed_reporting.py. Cover a hit, zero reads, a target absent
    # from the DB, competing alleles, the GDCS denominator and a mixed run.
    # From the repo root, run:
    # QT_QPA_PLATFORM=offscreen .env/bin/python -m pytest -q tests/test_mixed_reporting.py
    # Then check a new analysis in the GUI and its PDFs with known samples.
    return {group: css + table for group, table in tables.items()}



def remove_index_from_html(html_file_path):
    """
    Remove the index column from an HTML file.
    :param html_file_path: The path to the HTML file.
    """
    # Read the HTML file
    with open(html_file_path, 'r', encoding='utf-8') as f:
        html = f.read()

    # Parse the HTML
    soup = BeautifulSoup(html, 'html.parser')

    # Find the table
    table = soup.find('table')

    # Remove the first th element in the thead
    table.thead.tr.th.decompose()

    # Remove all th elements in the tbody
    for th in table.tbody.find_all('th'):
        th.decompose()

    # Write the modified HTML back to the file
    with open(html_file_path, 'w', encoding='utf-8') as f:
        f.write(str(soup))


def image_to_base64(image_path):
    """
    Convert an image to a base64 string.
    :param image_path: Path to the image file.
    :return: base64 string. of the image
    """
    with open(image_path, 'rb') as image_file:
        return base64.b64encode(image_file.read()).decode('utf-8')


def create_pdf_report(html_file_path, lab_name, num_strains, report_folder,
                      run_name, version, organism="E. coli"):
    """
    Create a PDF report from provided information and HTML table.

    Parameters:
    html_file_path (str): The path to the HTML file.
    lab_name (str): The name of the laboratory.
    num_strains (int): The number of strains processed.
    report_folder (str): The path to the report folder.
    run_name (str): The name of the run.
    version (str): The version of the software.
    """

    # Create the report folder if it doesn't exist
    os.makedirs(report_folder, exist_ok=True)

    # Define the lookup dictionary
    lab_info = {
        'GTA': ('2301 Midland Ave., Scarborough, ON, M1P 4R7', ''),
        'BUR': ('3155 Willington Green, Burnaby, BC, V5G 4P2', ''),
        'OLC': ('960 Carling Ave, Building 22 CEF, Ottawa, ON, K1A 0Y9', ''),
        'FFFM': ('960 Carling Ave, Building 22 CEF, Ottawa, ON, K1A 0Y9', ''),
        'DAR': ('1992 Agency Dr., Dartmouth, NS, B2Y 3Z7', ''),
        'CAL': ('3650 36 Street NW, Calgary, AB, T2L 2L1', ''),
        'STH': ('3400 Casavant Boulevard W., St. Hyacinthe, QC, J2S 8E3', '')
    }

    # Extract the laboratory information from the dictionary
    lab_details = lab_info.get(lab_name, ('', ''))[0]

    # Load the HTML table from the file
    with open(html_file_path, 'r', encoding='utf-8') as file:
        table_html = file.read()

    # Get the script path
    script_path = determine_script_path()

    # Load the HTML template
    #env = Environment(loader=FileSystemLoader(script_path))
    env = Environment(
    loader=FileSystemLoader(os.path.join(script_path, 'templates'))
    )
    template = env.get_template('report_template.html')

    # Convert image to Base64
    image_base64 = image_to_base64(os.path.join(script_path, 'images', 'CFIA_logo.png'))

    # Render the HTML content with dynamic data
    html_content = template.render(
        # added by Amin
        organism=organism,
        lab_name=lab_name,
        lab_address=lab_details,
        number=num_strains,
        version=version,
        table_html=table_html,
        date=datetime.today().strftime('%Y-%m-%d'),
        image_base64=image_base64  # Use Base64 string
    )

    # Save the rendered HTML to a temporary file
    temp_html_path = os.path.join(report_folder, f'{run_name}_temp.html')
    with open(temp_html_path, 'w', encoding='utf-8') as temp_html_file:
        temp_html_file.write(html_content)

    # Convert HTML to PDF using a system call to weasyprint
    output_pdf_path = os.path.join(report_folder, f'{run_name}_report.pdf')

    
    try:
        subprocess.run(
            [sys.executable, "-m", "weasyprint",
             temp_html_path, output_pdf_path], check=True
        )
    except FileNotFoundError as exc:
        # Raised if the executable is missing / cannot be executed
        print(
            f"Error running weasyprint: {exc}. "
            f"Check that it is installed and on PATH."
        )
    except subprocess.CalledProcessError as exc:
        # Raised when the executable runs but exits with a non-zero status
        print(
            f"Error creating PDF (weasyprint exited {exc.returncode}): {exc}"
        )
    finally:
        # Clean up the temporary HTML file
        os.remove(temp_html_path)


def handle_output(stream, capture_list):
    """
    Reads from a subprocess stream, line by line and prints to console.
    """
    for line in iter(stream.readline, ''):
        # Remove trailing newline
        line = line.rstrip()
        print(line)
        capture_list.append(line)


def wait_for_stable_file(file_path, checks=3, interval=0.2, timeout=10):
    """
    Wait until the file size is stable, indicating writing is complete.
    Returns True if stable, False if timeout.
    """

    last_size = -1
    stable_count = 0
    start = time.time()
    while time.time() - start < timeout:
        try:
            size = os.path.getsize(file_path)
        except OSError:
            size = -1
        if size == last_size and size > 0:
            stable_count += 1
            if stable_count >= checks:
                return True
        else:
            stable_count = 0
        last_size = size
        sleep(interval)
    return False


def main(
            folder_path,
            output_folder,
            csv_path,
            complete,
            config_file=None,
            metadata_file=None,
            test=False,
            sleep_time=20,
            lab_name='OLC',
            run_name='None',
            pid_store=None):
    """
    Main function to process all CSV files in a folder grouped by iteration.

    Parameters:
    folder_path (str): The path to the folder.
    output_folder (str): The path to the output folder.
    csv_path (str): The path to the PoreSIPPR outputs.
    complete (multiprocessing.Value): A flag to indicate if the process should
        be stopped.
    config_file (str): The path to the configuration file. Default is None.
    test (bool): A flag to indicate if the function is being run in test mode.
    sleep_time (int): The time to sleep between iterations. Default is 20.
    """
    # Read the config file and extract the barcode_values
    # replaced by Amin
    # The GUI creates one configuration row for each analysis.
    with open(config_file, 'r', encoding='utf-8') as f:
        configuration_rows = list(csv.DictReader(f))

    if len(configuration_rows) != 1:
        raise ValueError(
            "The GUI requires exactly one configuration row per analysis."
        )

    configuration = configuration_rows[0]
    # added by Amin
    # Read the organism saved by the GUI.
    # Older configuration files default to E. coli.
    organism = configuration.get('organism') or 'E. coli'
    if organism not in (*ORGANISM_DEFAULTS, 'Mix'):
        raise ValueError(f'Unsupported organism: {organism}')
    barcode_values = [value.strip(' "') for value in configuration['barcode_values'].split(',')]

    # The organism dropdown already assigns this value.
    # Older configuration files use the original E. coli default.
    genome_size = int(configuration.get('genome_size') or 5_000_000)

    if genome_size <= 0:
        raise ValueError("Genome size must be greater than zero.")
    # Read each assigned database once, even when many barcodes share it.
    reference_ids_by_path = {}

    # Create a dictionary to store the links for seqid:olnid:barcode
    link_dict = {}

    # Read the metadata file, and extract the links for seqid:olnid:barcode
    with open(metadata_file, 'r', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        for row in reader:
            barcode = int(row['Barcode'])
            if barcode not in {int(value) for value in barcode_values}:
                continue
            sample_organism = row.get('Organism') or organism
            if sample_organism not in ORGANISM_DEFAULTS:
                raise ValueError(f'Choose an organism for barcode {barcode}.')
            if organism != 'Mix' and sample_organism != organism:
                raise ValueError(f'Barcode {barcode} does not match the selected organism.')
            reference = os.path.abspath(row.get('Reference') or configuration['reference'])
            sample_genome_size = int(row.get('GenomeSize') or (
                ORGANISM_DEFAULTS[sample_organism][0] if organism == 'Mix' else genome_size
            ))
            if sample_genome_size <= 0:
                raise ValueError(f'Genome size must be positive for barcode {barcode}.')
            if row['SEQID'] in link_dict or any(int(value['Barcode']) == barcode for value in link_dict.values()):
                raise ValueError('Sample IDs and barcode assignments must be unique.')
            if reference not in reference_ids_by_path:
                reference_ids_by_path[reference] = {
                    record.id for record in SeqIO.parse(reference, 'fasta')
                }
                if not reference_ids_by_path[reference]:
                    raise ValueError(f'No reference sequences found in {reference}')
            # Populate link_dict with seqid as the key and a nested dictionary
            # {olnid: barcode} as the value
            link_dict[row['SEQID']] = {
                "OLNID": row['OLNID'],
                "Barcode": row['Barcode'],
                "Organism": sample_organism,
                "Reference": reference,
                "GenomeSize": sample_genome_size,
            }
    if {int(value['Barcode']) for value in link_dict.values()} != {int(value) for value in barcode_values}:
        raise ValueError('Every selected barcode must have a sample assignment.')

    # Delete the output_folder if it exists and recreate it
    if os.path.exists(output_folder):
        shutil.rmtree(output_folder)
    os.makedirs(output_folder, exist_ok=True)

    # Delete the processed_folder if it exists and recreate it
    processed_folder = os.path.join(folder_path, 'processed')
    if os.path.exists(processed_folder):
        shutil.rmtree(processed_folder)
    os.makedirs(processed_folder, exist_ok=True)

    # Determine the path of the script
    script_path = os.path.dirname(os.path.abspath(__file__))

    # Run PoreSippr using subprocess.Popen. Capture stdout and stderr
    if test:
        command = [
            #'/home/olcbio/miniconda3/envs/poresippr/bin/python',
            sys.executable,
            '-u',
            os.path.join(script_path, 'poresippr_placeholder.py'),
            config_file,
            '--sleep_time',
            str(sleep_time)
        ]
    else:
        command = [
            #'/home/olcbio/miniconda3/envs/poresippr/bin/python',
            sys.executable,
            '-u',
            #os.path.join(script_path, 'pipeline', 'poresippr_basecall_scheduler.py'),
            os.path.join(script_path, 'pipeline', 'poresippr_incremental_dorado_scheduler.py'),
            config_file,
            metadata_file,
            # use the genome size assigned by the organism dropdown.
            '--genome-size',
            str(genome_size)
        ]

    worker_process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1
    )

    # Lists to capture stdout and stderr
    stdout_capture = []
    stderr_capture = []

    # Create and start threads for handling stdout and stderr
    stdout_thread = threading.Thread(
        target=handle_output, args=(worker_process.stdout, stdout_capture)
    )
    stderr_thread = threading.Thread(
        target=handle_output, args=(worker_process.stderr, stderr_capture)
    )
    stdout_thread.start()
    stderr_thread.start()

    # Store the PID in pid_store if it's provided
    if pid_store is not None:
        pid_store.append(worker_process.pid)

    # Keep earlier samples if another CSV in the same iteration is not ready.
    # A later retry must include those samples in the table as well.
    pending_iteration_data = {}
    latest_pdf_iterations = {}
    while True:

        # Sleep for 1 second to allow the worker process to run
        sleep(1)

        # Check if the process should be stopped
        if complete.value:
            worker_process.terminate()
            break

        # Check if the worker process is still running
        # added std outputs to expose errors when running the GUI
        scheduler_finished = worker_process.poll() is not None
        if scheduler_finished:
            stdout_thread.join()
            stderr_thread.join()

            if worker_process.returncode != 0:
                error_message = '\n'.join(stderr_capture)
                raise RuntimeError(
                    f"Scheduler failed with exit code "
                    f"{worker_process.returncode}:\n{error_message}"
                )

            # Read the final CSVs before leaving the reporting loop.
        # changed by Amin
        # Get all CSV files in the csv_path
        all_csv_files = glob(os.path.join(csv_path, 'results', '*.csv'))

        # Group the CSV files by iteration
        csv_files_by_iteration = defaultdict(list)
        for csv_file in all_csv_files:
            iteration_match = re.search(r'iteration(\d+)', csv_file)
            if iteration_match:
                iteration = int(iteration_match.group(1))
                csv_files_by_iteration[iteration].append(csv_file)

        # Sort the iterations
        sorted_iterations = sorted(csv_files_by_iteration.keys())

        for iteration in sorted_iterations:
            # Check if the process should be stopped
            if complete.value:
                worker_process.terminate()
                break

            # Check if all barcodes are present in the CSV files for
            # the iteration
            csv_files_for_iteration = csv_files_by_iteration[iteration]
            # Report available barcodes while others are still receiving reads.

            # Reuse any samples read before an unfinished CSV was skipped.
            iteration_data = pending_iteration_data.get(iteration, {})
            changed_groups = set()

            # Create the output path
            output_path = os.path.join(
                output_folder, f'iteration_{iteration}.html'
            )

            # Extract the parent directory of folder_path
            parent_folder = os.path.dirname(folder_path)

            # Define the report folder inside the parent directory
            report_folder = os.path.join(parent_folder, 'reports')

            # Create the report folder if it doesn't exist
            os.makedirs(report_folder, exist_ok=True)

            for csv_file in sorted(csv_files_for_iteration):
                # Check if the CSV file has already been processed
                if os.path.exists(
                        os.path.join(
                            processed_folder,
                            os.path.basename(csv_file))):
                    continue

                # Wait for the CSV file to be fully written
                if not wait_for_stable_file(csv_file):
                    print(f"File {csv_file} not stable for reading.")
                    # Leave it unprocessed so the next pass can retry it.
                    continue

                # Process the CSV file
                df = parse_csv_file(csv_file)
                sample = re.sub(r'_iteration\d+\.csv$', '', os.path.basename(csv_file))
                sample_info = link_dict[sample]
                sample_organism = sample_info['Organism']
                reference_ids = reference_ids_by_path[sample_info['Reference']]
                data_dict = create_data_dict(
                    df=df,
                    csv_file=csv_file,
                    metadata_dict=link_dict,
                    organism=sample_organism,
                    reference_ids=reference_ids
                )
                # Keep numerical target measurements for the shared table.
                data_dict['Target evidence'] = build_target_evidence(
                    df=df,
                    organism=sample_organism,
                    reference_ids=reference_ids
                )
                data_dict['Organism'] = sample_organism
                iteration_data[csv_file] = data_dict
                pending_iteration_data[iteration] = iteration_data
                # Keep the original CSV order even when a file was retried.
                all_data = [iteration_data[path] for path in sorted(iteration_data)]

                changed_groups.add(sample_organism)

                # changed from move to copy2 by Amin
                # to avoid pointing to missing file in state.json records.
                # Move the processed CSV file to a different folder
                try:
                    shutil.copy2(csv_file, processed_folder)
                except Exception:
                    sleep(3)
                    shutil.copy2(csv_file, processed_folder)

            if changed_groups:
                # Publish all available groups together, once per pass.
                group_html = visualize_data(
                    all_data_df=pd.DataFrame(all_data), output_path=output_path,
                    organism=organism,
                )
                for group in ORGANISM_DEFAULTS:
                    if group not in changed_groups:
                        continue
                    if iteration < latest_pdf_iterations.get(group, -1):
                        continue
                    pdf_name = run_name
                    pdf_html_path = output_path
                    if organism == 'Mix':
                        # Distinct names prevent one organism replacing another.
                        suffix = re.sub(r'[^a-z0-9]+', '_', group.lower()).strip('_')
                        pdf_name = f'{run_name}_{suffix}'
                        pdf_html_path = os.path.join(report_folder, f'{pdf_name}_table.html')
                        with open(pdf_html_path, 'w', encoding='utf-8') as handle:
                            handle.write(group_html[group])
                    create_pdf_report(
                        html_file_path=pdf_html_path, lab_name=lab_name,
                        num_strains=sum(sample['Organism'] == group for sample in all_data),
                        report_folder=report_folder, run_name=pdf_name,
                        version=__version__, organism=group,
                    )
                    latest_pdf_iterations[group] = iteration

            # Only unfinished iterations need their samples kept for a retry.
            if len(iteration_data) == len(barcode_values):
                pending_iteration_data.pop(iteration, None)

        if scheduler_finished:
            break


if __name__ == "__main__":
    # Create a shared value for the complete flag
    process_complete = multiprocessing.Value('b', False)

    # Get the directory of the current script
    script_dir = os.path.dirname(os.path.realpath(__file__))

    # Construct the paths to the folders in the "test_files" directory
    test_files_dir = os.path.join(script_dir, 'test_files')

    # Create the parser and add arguments
    parser = argparse.ArgumentParser(description='Run PoreSippr tests.')
    parser.add_argument(
       'mode', type=str, nargs='?',
       choices=['prod', 'test'], default='prod',
       help='an optional argument to set the mode (default: prod)')

    # Parse the command line arguments
    args = parser.parse_args()

    # Check if a specific command line argument is provided
    if args.mode == 'test':
        # local_csv_path = os.path.join(test_files_dir, 'poresippr_out')
        local_csv_path = \
            '/home/adamkoziol/PycharmProjects/PoreSippR-GUI/config/' \
            'MIN-20240515'
        # local_folder_path = os.path.join(test_files_dir, 'output')
        local_folder_path = \
            '/home/adamkoziol/PycharmProjects/PoreSippR-GUI/config/output'
        # local_output_folder = os.path.join(test_files_dir, 'images')
        local_output_folder = \
            '/home/adamkoziol/PycharmProjects/PoreSippR-GUI/config/images'
        # local_config_file = os.path.join(test_files_dir, 'input.csv')
        local_config_file = \
            '/home/adamkoziol/PycharmProjects/PoreSippR-GUI/config/input.csv'
        local_metadata_file = \
            '/home/adamkoziol/PycharmProjects/PoreSippR-GUI/config/' \
            'metadata.csv'
        local_test = True

        local_run_name = 'MIN-20240515'
        local_lab_name = 'STH'
    else:
        local_csv_path = '/home/olcbio/Downloads/240125_MC26299/test_out'
        local_folder_path = '/home/olcbio/Downloads/240125_MC26299/output'
        local_output_folder = '/home/olcbio/Downloads/240125_MC26299/images'
        local_config_file = '/home/olcbio/PoreSippR-GUI/input.csv'
        local_metadata_file = '/home/olcbio/PoreSippR-GUI/metadata.csv'
        local_test = False
        local_run_name = '240125_MC26299'
        local_lab_name = 'OLC'

    main(
        csv_path=local_csv_path,
        folder_path=local_folder_path,
        output_folder=local_output_folder,
        complete=process_complete,
        config_file=local_config_file,
        metadata_file=local_metadata_file,
        test=local_test,
        sleep_time=20,
        run_name=local_run_name,
        lab_name=local_lab_name
      )
