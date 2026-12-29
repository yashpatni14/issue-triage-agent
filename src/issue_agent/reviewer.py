"""Optional second agent that checks the first draft."""


class ReviewedChat:
    def __init__(self, chat):
        self.chat = chat
        self.last_usage = (0, 0)

    def draft(self, *args, **kwargs):
        first = self.chat.draft(*args, **kwargs)
        used = getattr(self.chat, "last_usage", (0, 0))
        second = self.chat.draft(*args, previous_draft=first.model_dump(), **kwargs)
        more = getattr(self.chat, "last_usage", (0, 0))
        self.last_usage = (used[0] + more[0], used[1] + more[1])
        return second
