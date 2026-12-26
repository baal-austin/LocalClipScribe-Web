"""Private local development storage; root must be exclusively service-controlled."""
import os
import tempfile
from pathlib import Path
from uuid import UUID

from app.core.domain import AssetRef
from app.core.execution import ExecutionContext
from app.core.provider_errors import ProviderError, ProviderErrorCode


class LocalStorage:
    def __init__(self, root: Path, max_bytes: int = 500 * 1024 * 1024):
        if max_bytes <= 0:
            raise ValueError("invalid storage limit")
        self._read_root = Path(root).absolute()
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.max_bytes = max_bytes

    def _path(self, asset: AssetRef, ctx: ExecutionContext) -> Path:
        ctx.require_asset(asset)
        if not isinstance(asset.user_id, UUID) or not isinstance(asset.asset_id, UUID):
            raise ProviderError(ProviderErrorCode.ACCESS_DENIED)
        directory = self.root / str(asset.user_id)
        if directory.is_symlink():
            raise ProviderError(ProviderErrorCode.ACCESS_DENIED)
        directory.mkdir(mode=0o700, exist_ok=True)
        path = directory / str(asset.asset_id)
        if path.is_symlink():
            raise ProviderError(ProviderErrorCode.ACCESS_DENIED)
        return path

    def path_for(self, asset: AssetRef, ctx: ExecutionContext) -> Path:
        """Return a validated private path for trusted local media tooling."""
        return self._path(asset, ctx)

    async def put(self, asset, chunks, ctx):
        path = self._path(asset, ctx)
        fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".upload-")
        try:
            with os.fdopen(fd, "wb") as handle:
                total = 0
                async for chunk in chunks:
                    ctx.checkpoint()
                    total += len(chunk)
                    if total > self.max_bytes:
                        raise ProviderError(ProviderErrorCode.INVALID_MEDIA)
                    handle.write(chunk)
                if not total:
                    raise ProviderError(ProviderErrorCode.INVALID_MEDIA)
            ctx.checkpoint()
            # Atomic no-replace publication on a filesystem supporting hard links.
            os.link(temporary, path)
        except FileExistsError:
            raise ProviderError(ProviderErrorCode.ACCESS_DENIED) from None
        finally:
            Path(temporary).unlink(missing_ok=True)

    async def open(self, asset, ctx):
        path = self._path(asset, ctx)
        try:
            with path.open("rb") as handle:
                total = 0
                while True:
                    ctx.checkpoint()
                    chunk = handle.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > self.max_bytes:
                        raise ProviderError(ProviderErrorCode.INVALID_MEDIA)
                    yield chunk
        except FileNotFoundError:
            raise ProviderError(ProviderErrorCode.ASSET_NOT_READY) from None

    async def delete(self, asset, ctx):
        self._path(asset, ctx).unlink(missing_ok=True)

    def open_private(self, asset, ctx):
        """Pin every Windows directory component and a non-reparse file until close.

        Directory handles deny delete sharing; final file denies write/delete.
        Trusted tool path_for remains unchanged. HTTP never uses storage_key.
        """
        ctx.require_asset(asset)
        if not isinstance(asset.user_id, UUID) or not isinstance(asset.asset_id, UUID):
            raise OSError("invalid private asset")
        if os.name=="posix":
            import stat
            parent=os.open(self.root,os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                tenant=os.open(str(asset.user_id),os.O_DIRECTORY | os.O_NOFOLLOW,dir_fd=parent)
                try:
                    fd=os.open(str(asset.asset_id),os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,dir_fd=tenant)
                finally:
                    os.close(tenant)
            finally:
                os.close(parent)
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                os.close(fd)
                raise OSError("private object unavailable")
            return os.fdopen(fd,"rb")
        import ctypes
        import msvcrt
        import stat
        from ctypes import wintypes as w
        api=ctypes.WinDLL('kernel32',use_last_error=True)
        api.CreateFileW.argtypes=[w.LPCWSTR,w.DWORD,w.DWORD,w.LPVOID,w.DWORD,w.DWORD,w.HANDLE]
        api.CreateFileW.restype=w.HANDLE
        api.CloseHandle.argtypes=[w.HANDLE]
        api.GetFileInformationByHandleEx.argtypes=[w.HANDLE,ctypes.c_int,w.LPVOID,w.DWORD]
        path=self._read_root/str(asset.user_id)/str(asset.asset_id)
        handles=[];file=None;fd=None
        try:
            if '..' in path.parts: raise OSError('invalid root')
            current=Path(path.anchor)
            components=[current]
            for part in path.parts[1:]:
                current=current/part;components.append(current)
            for index,component in enumerate(components):
                directory=index<len(components)-1
                h=api.CreateFileW(str(component),0x80000000,3 if directory else 1,None,3,
                                 0x00200000|(0x02000000 if directory else 0),None)
                if h==w.HANDLE(-1).value: raise OSError('private file unavailable')
                handles.append(h)
                tags=(w.DWORD*2)()
                if not api.GetFileInformationByHandleEx(h,9,tags,ctypes.sizeof(tags)) or tags[0]&0x400:
                    raise OSError('reparse refused')
            fd=msvcrt.open_osfhandle(handles[-1],os.O_RDONLY|os.O_BINARY)
            handles.pop()
            file=os.fdopen(fd,'rb');fd=None
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode): raise OSError('not regular')
            class PinnedReader:
                def __getattr__(self,name): return getattr(file,name)
                def close(self):
                    file.close()
                    while handles: api.CloseHandle(handles.pop())
            return PinnedReader()
        except BaseException:
            if file: file.close()
            if fd is not None: os.close(fd)
            while handles: api.CloseHandle(handles.pop())
            raise
