"""Store blobs by content. Check all references before deletion because an audit record can
still need bytes no media row names. Only a story frame's bytes are ever deleted, and only when
no other row names them; every other blob is kept.
"""

from nora.infra.blobs.filesystem import FilesystemBlobStore
from nora.infra.blobs.rustfs import RustfsBlobStore

__all__ = ["FilesystemBlobStore", "RustfsBlobStore"]
