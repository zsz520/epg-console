from whitenoise.storage import CompressedStaticFilesStorage


class ArchiveStaticStorage(CompressedStaticFilesStorage):
    def url(self, name):
        # The original templates contain names such as " ./css/mxd.css".
        return super().url(name.strip().removeprefix('./').lstrip('/'))
