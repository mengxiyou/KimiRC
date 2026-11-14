"""Local libpinyin ABI 15; no daemon, cloud input, learning or text persistence."""
import ctypes as C
from collections.abc import Sequence
from pathlib import Path

MAX_PINYIN = 48
PRELOAD_CANDIDATES = 30


class LazyCandidates(Sequence):
    """Candidate strings backed by libpinyin and decoded on first access.

    libpinyin builds the complete candidate vector in its instance.  The
    expensive part for this Python wrapper is copying every UTF-8 string out
    of that vector on each keystroke, so keep the count and fetch strings by
    index as the UI reaches later pages.
    """

    def __init__(self, engine, count, preload=PRELOAD_CANDIDATES):
        self.engine = engine
        self.count = int(count)
        self.values = {}
        for index in range(min(self.count, preload)):
            self._load(index)

    def _load(self, index):
        if index not in self.values:
            self.values[index] = self.engine._candidate_string(index)
        return self.values[index]

    def __len__(self):
        return self.count

    def __getitem__(self, index):
        if isinstance(index, slice):
            start, stop, step = index.indices(self.count)
            return [self[i] for i in range(start, stop, step)]
        if index < 0:
            index += self.count
        if not 0 <= index < self.count:
            raise IndexError(index)
        return self._load(index)

    def __iter__(self):
        for index in range(self.count):
            yield self._load(index)


class PinyinEngine:
    def __init__(self):
        self.context = self.instance = None
        self.raw = ""
        self.candidates = LazyCandidates(self, 0)
        self.pointers = {}
        self.lib = C.CDLL("libpinyin.so.15")
        ptr, uint = C.c_void_p, C.c_uint

        def bind(name, result, *args):
            try:
                func = getattr(self.lib, "pinyin_" + name)
            except AttributeError as error:
                raise RuntimeError("libpinyin ABI 缺少符号: pinyin_" + name) from error
            func.restype, func.argtypes = result, args
            setattr(self, name, func)

        bind("init", ptr, C.c_char_p, C.c_char_p)
        bind("fini", None, ptr)
        bind("load_phrase_library", C.c_bool, ptr, C.c_uint8)
        bind("alloc_instance", ptr, ptr)
        bind("free_instance", None, ptr)
        bind("reset", C.c_bool, ptr)
        bind("parse_more_full_pinyins", C.c_size_t, ptr, C.c_char_p)
        bind("guess_sentence", C.c_bool, ptr)
        bind("guess_candidates", C.c_bool, ptr, C.c_size_t, uint)
        bind("get_n_candidate", C.c_bool, ptr, C.POINTER(uint))
        bind("get_candidate", C.c_bool, ptr, uint, C.POINTER(ptr))
        bind("get_candidate_string", C.c_bool, ptr, ptr, C.POINTER(C.c_char_p))
        bind("choose_candidate", C.c_int, ptr, C.c_size_t, ptr)
        directories = sorted(Path("/usr/lib").glob("*/libpinyin/data"))
        directories += [Path("/usr/lib/libpinyin/data")]
        directory = next((p for p in directories if (p / "table.conf").is_file()), None)
        if directory is None:
            raise RuntimeError("缺少 libpinyin 拼音词库")
        self.context = self.init(str(directory).encode(), None)
        if not self.context:
            raise RuntimeError("无法初始化拼音词库")
        try:
            self.load_phrase_library(self.context, 1)
            self.load_phrase_library(self.context, 3)
            self.instance = self.alloc_instance(self.context)
            if not self.instance:
                raise RuntimeError("无法初始化拼音输入")
        except Exception:
            self.close()
            raise

    def update(self, raw):
        if len(raw) > MAX_PINYIN or any(c not in "abcdefghijklmnopqrstuvwxyz'" for c in raw):
            raise ValueError("Invalid pinyin composition")
        self.raw = raw
        self.pointers = {}
        self.candidates = LazyCandidates(self, 0)
        self.reset(self.instance)
        if not raw:
            return
        self.parsed = self.parse_more_full_pinyins(self.instance, raw.encode("ascii"))
        if not self.parsed:
            return
        self.guess_sentence(self.instance)
        # Full-sentence candidates followed by frequency-ranked phrases.
        self.guess_candidates(self.instance, 0, 2 | 4 | 8 | 16)
        count = C.c_uint()
        self.get_n_candidate(self.instance, C.byref(count))
        self.candidates = LazyCandidates(self, count.value)

    def _candidate_pointer(self, index):
        pointer = self.pointers.get(index)
        if pointer is None:
            pointer = C.c_void_p()
            if not self.get_candidate(self.instance, index, C.byref(pointer)):
                raise IndexError(index)
            self.pointers[index] = pointer
        return pointer

    def _candidate_string(self, index):
        pointer = self._candidate_pointer(index)
        value = C.c_char_p()
        if not self.get_candidate_string(self.instance, pointer, C.byref(value)) or not value.value:
            return ""
        return value.value.decode("utf-8")

    def choose(self, index):
        if not 0 <= index < len(self.candidates):
            return ""
        chosen = self.candidates[index]
        offset = self.choose_candidate(self.instance, 0, self._candidate_pointer(index))
        # ABI 15 uses the phonetic matrix's raw-input column (verified against
        # 2.8.1 and its choose_candidate implementation), including apostrophes.
        if not 0 < offset <= self.parsed <= len(self.raw):
            raise RuntimeError("拼音候选范围无效")
        remaining = self.raw[offset:].lstrip("'")
        self.update(remaining)
        return chosen

    def close(self):
        if self.instance:
            self.free_instance(self.instance)
            self.instance = None
        if self.context:
            self.fini(self.context)
            self.context = None
