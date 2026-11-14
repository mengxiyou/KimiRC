"""Selection and expansion state, independent of GTK and incoming snapshots."""
CHUNK = 6000
VISIBLE_ITEMS = 32


def entry(key, title, body, clipped=False, role=None):
    return dict(id=key, title=title, text=body, preview=" ".join(body[:180].split()),
                clipped=clipped, **({"role": role} if role else {}))


class FoldState:
    def __init__(self, follow_latest=False):
        self.follow_latest = follow_latest
        self.contents = {}
        self.entries = []
        self.selected = None
        self.expanded = set()
        self.parts = {}
        self.offsets = {}

    @property
    def index(self):
        return next((i for i, item in enumerate(self.entries) if item["id"] == self.selected), 0)

    def replace(self, entries, allow_follow=True):
        old_index, initial = self.index, self.selected is None
        contents = {item["id"]: (item["title"], item["text"]) for item in entries if not item.get("action")}
        follow = allow_follow and self.follow_latest and bool(contents) and any(self.contents.get(key) != value for key, value in contents.items())
        self.contents = contents
        self.entries = entries
        keys = {item["id"] for item in entries}
        self.expanded.intersection_update(keys)
        self.parts = {key: value for key, value in self.parts.items() if key in keys}
        self.offsets = {key: value for key, value in self.offsets.items() if key in keys}
        if self.selected not in keys:
            self.selected = entries[-1 if initial else min(old_index, len(entries) - 1)]["id"] if entries else None
        for item in entries:
            key = item["id"]
            self.parts[key] = min(self.parts.get(key, 0), self.part_count(item) - 1)
        if follow:
            latest = entries[-1]
            self.selected = latest["id"]
        return follow

    @staticmethod
    def part_count(item):
        return max(1, (len(item["text"]) + CHUNK - 1) // CHUNK)

    def move(self, direction):
        if self.entries:
            self.selected = self.entries[max(0, min(len(self.entries) - 1, self.index + direction))]["id"]

    def move_to_boundary(self, direction):
        messages = [item for item in self.entries if not item.get("action")]
        if messages:
            self.selected = messages[0 if direction < 0 else -1]["id"]

    def toggle(self):
        if self.selected is not None:
            if self.selected in self.expanded:
                self.expanded.remove(self.selected)
            else:
                self.expanded.add(self.selected)

    def visible(self):
        start = self.index // VISIBLE_ITEMS * VISIBLE_ITEMS
        return self.entries[start:start + VISIBLE_ITEMS]
