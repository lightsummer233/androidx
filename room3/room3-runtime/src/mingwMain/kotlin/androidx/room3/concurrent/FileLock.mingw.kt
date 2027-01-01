/*
 * Copyright 2026 The Android Open Source Project
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *      http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

package androidx.room3.concurrent

import kotlinx.cinterop.ExperimentalForeignApi
import kotlinx.cinterop.alloc
import kotlinx.cinterop.convert
import kotlinx.cinterop.memScoped
import kotlinx.cinterop.ptr
import kotlinx.cinterop.sizeOf
import platform.posix.memset
import platform.windows.CloseHandle
import platform.windows.CreateFileW
import platform.windows.FILE_ATTRIBUTE_NORMAL
import platform.windows.FILE_SHARE_READ
import platform.windows.FILE_SHARE_WRITE
import platform.windows.GENERIC_READ
import platform.windows.GENERIC_WRITE
import platform.windows.GetLastError
import platform.windows.HANDLE
import platform.windows.INVALID_HANDLE_VALUE
import platform.windows.LOCKFILE_EXCLUSIVE_LOCK
import platform.windows.LockFileEx
import platform.windows.OPEN_ALWAYS
import platform.windows.OVERLAPPED
import platform.windows.UnlockFileEx

/**
 * A mutually exclusive advisory file lock implementation for Windows.
 *
 * The lock is cooperative and only protects the critical region from other [FileLock] users in
 * other processes with the same `filename`. Do not use this class on its own, instead use
 * [ExclusiveLock] which guarantees in-process locking too.
 */
@OptIn(ExperimentalForeignApi::class)
internal actual class FileLock actual constructor(filename: String) {
    private val lockFilename = "$filename.lck"
    private var lockHandle: HANDLE? = null

    actual fun lock() {
        if (lockHandle != null) {
            return
        }
        val handle =
            CreateFileW(
                lpFileName = lockFilename,
                dwDesiredAccess = (GENERIC_READ or GENERIC_WRITE.toUInt()),
                dwShareMode = (FILE_SHARE_READ or FILE_SHARE_WRITE).toUInt(),
                lpSecurityAttributes = null,
                dwCreationDisposition = OPEN_ALWAYS.toUInt(),
                dwFlagsAndAttributes = FILE_ATTRIBUTE_NORMAL.toUInt(),
                hTemplateFile = null,
            )
        check(handle != null && handle != INVALID_HANDLE_VALUE) {
            "Unable to open lock file (Win32 error ${GetLastError()}): '$lockFilename'."
        }
        try {
            memScoped {
                val overlapped = alloc<OVERLAPPED>()
                memset(overlapped.ptr, 0, sizeOf<OVERLAPPED>().convert())
                val locked =
                    LockFileEx(
                        hFile = handle,
                        dwFlags = LOCKFILE_EXCLUSIVE_LOCK.toUInt(),
                        dwReserved = 0u,
                        nNumberOfBytesToLockLow = UInt.MAX_VALUE,
                        nNumberOfBytesToLockHigh = UInt.MAX_VALUE,
                        lpOverlapped = overlapped.ptr,
                    )
                if (locked == 0) {
                    error("Unable to lock file (Win32 error ${GetLastError()}): '$lockFilename'.")
                }
            }
            lockHandle = handle
        } catch (ex: Throwable) {
            CloseHandle(handle)
            throw ex
        }
    }

    actual fun unlock() {
        val handle = lockHandle ?: return
        try {
            memScoped {
                val overlapped = alloc<OVERLAPPED>()
                memset(overlapped.ptr, 0, sizeOf<OVERLAPPED>().convert())
                val unlocked =
                    UnlockFileEx(
                        hFile = handle,
                        dwReserved = 0u,
                        nNumberOfBytesToUnlockLow = UInt.MAX_VALUE,
                        nNumberOfBytesToUnlockHigh = UInt.MAX_VALUE,
                        lpOverlapped = overlapped.ptr,
                    )
                if (unlocked == 0) {
                    error("Unable to unlock file (Win32 error ${GetLastError()}): '$lockFilename'.")
                }
            }
        } finally {
            CloseHandle(handle)
            lockHandle = null
        }
    }
}
