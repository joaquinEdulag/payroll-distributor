"""Exclusive nonblocking worker lock on the shared local volume."""
import errno
import os

if os.name=='nt':
    import msvcrt
    def try_lock(file):
        file.seek(0,2)
        if file.tell()==0:
            file.write(b'\0');file.flush()
        file.seek(0)
        try:
            msvcrt.locking(file.fileno(),msvcrt.LK_NBLCK,1)
        except OSError as exc:
            if exc.errno in (errno.EACCES,errno.EAGAIN,errno.EDEADLK):
                raise BlockingIOError from exc
            raise
else:
    import fcntl
    def try_lock(file):
        fcntl.flock(file,fcntl.LOCK_EX|fcntl.LOCK_NB)
