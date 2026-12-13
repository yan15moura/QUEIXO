"""Catálogo local e downloads por questão."""

from contextlib import closing, contextmanager
from hashlib import md5
from pathlib import Path
import re
from shutil import rmtree
import sqlite3
from tempfile import NamedTemporaryFile, TemporaryDirectory
from time import time_ns
from unicodedata import combining, normalize
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zipfile import ZipFile


DRIVE_DOWNLOAD = "https://drive.usercontent.google.com/download"
DRIVE_TOKEN = re.compile(r"[\w-]+", re.ASCII)
QUESTION_CODE = re.compile(r"[A-Z]-[0-9]{4}")
DIFFICULTIES = ("Muito fácil", "Fácil", "Média", "Difícil", "Muito difícil")
SEED = Path(__file__).with_name("questoes.sqlite")
CHUNK = 256 * 1024
CACHE_LIMIT = 10


class CatalogError(Exception):
    pass


def search_key(text):
    return "".join(char for char in normalize("NFKD", text.casefold()) if not combining(char))


class Catalog:
    def __init__(self, directory):
        self.directory = directory
        self.database = SEED.resolve().as_uri() + "?mode=ro"
        self.cache = directory / "cache"

    def connect(self):
        connection = sqlite3.connect(self.database, uri=True)
        connection.row_factory = sqlite3.Row
        return closing(connection)

    def options(self, field):
        if field not in ("ano", "dificuldade", "assunto"):
            raise ValueError(field)
        with self.connect() as db:
            values = [str(row[0]) for row in db.execute(f"SELECT DISTINCT {field} FROM questoes ORDER BY {field}")]
        if field == "dificuldade":
            return [level for level in DIFFICULTIES if level in values]
        return values

    def search(self, query="", **filters):
        conditions, values = [], []
        for field, value in filters.items():
            if value:
                if field not in ("ano", "dificuldade", "assunto"):
                    raise ValueError(field)
                conditions.append(f"{field} = ?")
                values.append(value)
        words = search_key(query).split()
        for word in words:
            conditions.append("(instr(search_key(titulo), ?) OR instr(search_key(codigo), ?))")
            values.extend((word, word))
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        with self.connect() as db:
            if words:
                db.create_function("search_key", 1, search_key, deterministic=True)
            return db.execute("SELECT * FROM questoes" + where + " ORDER BY ano DESC, codigo", values).fetchall()

    def progress(self, solved, field=None):
        if field not in (None, "ano", "dificuldade", "assunto"):
            raise ValueError(field)
        counts = {}
        with self.connect() as db:
            column = field or "NULL"
            for code, group in db.execute(f"SELECT codigo, {column} FROM questoes"):
                key = None if group is None else str(group)
                done, total = counts.get(key, (0, 0))
                counts[key] = (done + (code in solved), total + 1)
        return counts

    def cached_question_code(self, package):
        try:
            parts = package.resolve().relative_to(self.cache.resolve()).parts
        except (OSError, ValueError):
            return None
        if len(parts) != 3 or parts[-1] != "testes.zip" or not QUESTION_CODE.fullmatch(parts[0]):
            return None
        return parts[0]

    def question_for_cached_package(self, package):
        code = self.cached_question_code(package)
        if code is None:
            return None
        with self.connect() as db:
            return db.execute("SELECT * FROM questoes WHERE codigo = ?", (code,)).fetchone()

    def solved_questions(self):
        progress = self.directory / "progresso.sqlite"
        if not progress.is_file():
            return set()
        with closing(sqlite3.connect(progress.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            return {row[0] for row in db.execute("SELECT codigo FROM resolvidas")}

    @contextmanager
    def progress_access(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.directory / "progresso.sqlite")) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS resolvidas (codigo TEXT PRIMARY KEY)")
            db.execute("CREATE TABLE IF NOT EXISTS erros (codigo TEXT PRIMARY KEY, tentativas INTEGER NOT NULL)")
            yield db

    def record_solved(self, code):
        with self.progress_access() as db:
            db.execute("INSERT OR IGNORE INTO resolvidas VALUES (?)", (code,))
            db.execute("DELETE FROM erros WHERE codigo = ?", (code,))

    def record_wrong_answer(self, code):
        with self.progress_access() as db:
            row = db.execute("""
                INSERT INTO erros (codigo, tentativas) VALUES (?, 1)
                ON CONFLICT(codigo) DO UPDATE SET tentativas = tentativas + 1
                RETURNING tentativas
            """, (code,)).fetchone()
            return row[0]

    @contextmanager
    def cache_access(self):
        self.cache.mkdir(parents=True, exist_ok=True)
        # Serialize cache writes and eviction across windows and app instances.
        with closing(sqlite3.connect(self.cache / "uso.sqlite", timeout=15)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS uso (codigo TEXT PRIMARY KEY, acesso INTEGER NOT NULL)")
            yield db

    def remember(self, usage, folder):
        previous = usage.execute("SELECT coalesce(max(acesso), 0) FROM uso").fetchone()[0]
        usage.execute("INSERT OR REPLACE INTO uso VALUES (?, ?)", (folder.name, max(time_ns(), previous + 1)))
        times = dict(usage.execute("SELECT codigo, acesso FROM uso"))
        candidates = []
        leftovers = []
        cache_root = self.cache.resolve()
        for path in self.cache.iterdir():
            if not QUESTION_CODE.fullmatch(path.name):
                continue
            try:
                if not path.is_dir() or path.is_symlink() or path.resolve() != cache_root / path.name:
                    continue
                has_tests = any(path.glob("*/testes.zip"))
                has_pdf = any(path.glob("*/enunciado.pdf")) or any(path.glob("*/enunciado.zip"))
                if has_pdf and has_tests:
                    candidates.append((times.get(path.name, path.stat().st_mtime_ns), path.name, path))
                else:
                    leftovers.append(path)
            except FileNotFoundError:
                continue
        evicted = [path for _, _, path in sorted(candidates, reverse=True)[CACHE_LIMIT:]]
        for path in evicted + leftovers:
            # A PDF viewer can keep a file locked. Retry removal on the next access.
            rmtree(path, ignore_errors=True)
            if not path.exists():
                usage.execute("DELETE FROM uso WHERE codigo = ?", (path.name,))

    def prepare(self, question, cancel):
        code = question["codigo"]
        if not QUESTION_CODE.fullmatch(code):
            raise CatalogError("Código de questão inválido.")
        stem = question["nome_zip"]
        names = (f"pdf{stem}.zip", f"teste{stem}.zip")
        with self.connect() as db:
            links = {row["nome"]: row for row in db.execute(
                "SELECT * FROM arquivos_drive WHERE nome IN (?, ?)", names,
            )}
        if len(links) != len(names):
            raise CatalogError("Esta questão ainda não tem PDF e testes vinculados no catálogo.")
        pdf_entry, tests_entry = (links[name] for name in names)
        if any(not re.fullmatch(r"[0-9a-f]{32}", entry["checksum"]) for entry in (pdf_entry, tests_entry)):
            raise CatalogError("Dados inválidos no catálogo.")

        folder = self.cache / code
        pdf = folder / pdf_entry["checksum"] / "enunciado.pdf"
        tests = folder / tests_entry["checksum"] / "testes.zip"
        legacy_zip = pdf.with_suffix(".zip")
        with self.cache_access() as usage:
            if cancel.is_set():
                raise CatalogError("Download cancelado.")
            pdf_ready = pdf.is_file()
            tests_ready = tests.is_file() and tests.stat().st_size == tests_entry["tamanho"]
            if not (pdf_ready and tests_ready):
                with TemporaryDirectory(prefix="download-", dir=self.cache) as temporary:
                    stage = Path(temporary)
                    if not pdf_ready:
                        source = legacy_zip
                        if not source.is_file() or source.stat().st_size != pdf_entry["tamanho"]:
                            source = stage / "enunciado.zip"
                            download(source, pdf_entry, cancel)
                        unpack_pdf(source, stage / pdf.name)
                    if not tests_ready:
                        download(stage / tests.name, tests_entry, cancel)
                    if cancel.is_set():
                        raise CatalogError("Download cancelado.")
                    for path in (pdf, tests):
                        staged = stage / path.name
                        if staged.is_file():
                            path.parent.mkdir(parents=True, exist_ok=True)
                            staged.replace(path)
            self.remember(usage, folder)
        return pdf, tests


def drive_request(entry):
    file_id = entry["id"]
    resource_key = entry["chave"]
    if not DRIVE_TOKEN.fullmatch(file_id) or (resource_key and not DRIVE_TOKEN.fullmatch(resource_key)):
        raise CatalogError("ID de arquivo do Drive inválido.")
    params = {"id": file_id, "export": "download", "confirm": "t"}
    if resource_key:
        params["resourcekey"] = resource_key
    request = Request(DRIVE_DOWNLOAD + "?" + urlencode(params))
    try:
        return urlopen(request, timeout=25)
    except HTTPError as error:
        if error.code in (400, 401, 403, 404):
            raise CatalogError("O Drive recusou o acesso. Confira se o arquivo continua compartilhado.") from error
        raise CatalogError(f"O Drive retornou erro HTTP {error.code}. Tente novamente.") from error
    except URLError as error:
        raise CatalogError("Não foi possível conectar ao Google Drive.") from error


def download(path, entry, cancel):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        checksum = md5(usedforsecurity=False)
        size = 0
        with (
            drive_request(entry) as response,
            NamedTemporaryFile(dir=path.parent, suffix=".parcial", delete=False) as output,
        ):
            temp = Path(output.name)
            if response.headers.get_content_type() == "text/html":
                raise CatalogError("O Drive retornou uma página no lugar do ZIP. Confira o acesso ao arquivo.")
            while chunk := response.read(CHUNK):
                if cancel.is_set():
                    raise CatalogError("Download cancelado.")
                size += len(chunk)
                if size > entry["tamanho"]:
                    raise CatalogError("O download retornou mais dados que o esperado.")
                checksum.update(chunk)
                output.write(chunk)
        if size != entry["tamanho"] or checksum.hexdigest() != entry["checksum"]:
            raise CatalogError("O ZIP recebido está incompleto ou é diferente do que consta no catálogo.")
        temp.replace(path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def unpack_pdf(source, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with ZipFile(source) as archive:
            files = [item for item in archive.infolist() if not item.is_dir()]
            if len(files) != 1 or not files[0].filename.lower().endswith(".pdf"):
                raise CatalogError("O ZIP do enunciado precisa conter um PDF.")
            with archive.open(files[0]) as stream, NamedTemporaryFile(dir=path.parent, delete=False) as out:
                temp = Path(out.name)
                header = stream.read(5)
                if header != b"%PDF-":
                    raise CatalogError("O arquivo do enunciado não é um PDF válido.")
                out.write(header)
                while chunk := stream.read(CHUNK):
                    out.write(chunk)
        temp.replace(path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
