"""CSV snapshots and reversible CSV safety metadata without whole-file reads."""
import csv
import hashlib
import io
import json
from pathlib import Path
import shutil

from src.reporting.csv_safety import escape_cell,decode_cell,notes_path,validate_export_metadata,POLICY
from src.core.calculation_cache import atomic_json


def file_sha(path):
    digest=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''): digest.update(block)
    return digest.hexdigest()


class CSVInput:
    def __init__(self,path,delimiter=',',known_sha=None):
        if delimiter not in (',',';','\t'): raise ValueError('Choose comma, semicolon or tab delimiter')
        self.path=Path(path);self.delimiter=delimiter;self.marker=None;self.stream=None
        try:
            self.stream=self.path.open(encoding='utf-8-sig',newline='')
            self.reader=csv.reader(self.stream,delimiter=delimiter,strict=True)
            actual=next(self.reader)
            sidecar=notes_path(self.path)
            if sidecar.is_file():
                document=json.loads(sidecar.read_text(encoding='utf-8'))
                marker=document.get('csv_safety') if isinstance(document,dict) else None
                if marker is not None:
                    if delimiter!=',': raise ValueError('Marked DockScreen CSV requires comma delimiter')
                    if not isinstance(marker,dict) or marker.get('sha256')!=(known_sha or file_sha(self.path)):
                        raise ValueError('CSV safety metadata does not match the file checksum')
                    header=io.StringIO(newline='');csv.writer(header).writerow(actual)
                    data=header.getvalue().encode('utf-8')
                    # Reuse the existing schema/header checks after streaming full-file hash verification.
                    validate_export_metadata(data,{**marker,'sha256':hashlib.sha256(data).hexdigest()})
                    self.marker=marker
            self.headers=self.marker['headers'] if self.marker else actual
            if not self.headers or any(not h for h in self.headers) or len(set(self.headers))!=len(self.headers):
                raise ValueError('CSV headers must be nonempty and unique')
        except (UnicodeError,csv.Error,StopIteration) as error:
            if self.stream: self.stream.close()
            raise ValueError(f'Invalid UTF-8 CSV: {error}') from error
        except BaseException:
            if self.stream:self.stream.close()
            raise

    def records(self):
        count=0
        try:
            for record in self.reader:
                if len(record)!=len(self.headers): raise ValueError('CSV record length does not match its headers')
                row=dict(zip(self.headers,record))
                if self.marker:
                    for key in self.marker['text_columns']:row[key]=decode_cell(row[key])
                count+=1
                yield row
        except (UnicodeError,csv.Error) as error: raise ValueError(f'Invalid UTF-8 CSV: {error}') from error
        if not count: raise ValueError('CSV has no data rows')

    def __enter__(self): return self
    def __exit__(self,*args):self.stream.close()


class CSVOutput:
    """Stage-local streaming writer, finalized with the same hash-bound safety sidecar."""
    def __init__(self,path,headers,text_columns,notes):
        self.path=Path(path);self.headers=list(headers);self.text_columns=list(text_columns);self.notes=notes
        self.stream=self.path.open('w',encoding='utf-8',newline='')
        self.writer=csv.writer(self.stream);self.writer.writerow([escape_cell(h) for h in self.headers])

    def row(self,row):
        values=[]
        for key in self.headers:
            value=row.get(key,'')
            if key in self.text_columns:value=escape_cell(value)
            elif isinstance(value,str) and escape_cell(value)!=value:raise ValueError('Formula-like text is not a numeric CSV value')
            values.append(value)
        self.writer.writerow(values)

    def __enter__(self):return self
    def __exit__(self,kind,*args):
        self.stream.close()
        if kind is None:
            marker={'version':1,'policy':POLICY,'sha256':file_sha(self.path),'headers':self.headers,
                    'text_columns':self.text_columns,'headers_escaped':True,'delimiter':',',
                    'name_column':'name' if 'name' in self.headers else None,'smiles_column':'smiles' if 'smiles' in self.headers else None}
            atomic_json(notes_path(self.path),{**self.notes,'csv_safety':marker})


def snapshot(source,destination):
    source,destination=Path(source),Path(destination)
    before=source.stat()
    with source.open('rb') as incoming,destination.open('xb') as outgoing:
        shutil.copyfileobj(incoming,outgoing,1024*1024)
    after=source.stat()
    if (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns): raise ValueError('Source CSV changed while being copied')
    if notes_path(source).is_file():shutil.copyfile(notes_path(source),notes_path(destination))
    return file_sha(destination)
