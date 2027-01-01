package moe.awainatsu.consumer

import kotlin.random.Random
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlinx.coroutines.test.runTest
import okio.FileSystem

class ConsumerSmokeTest {
    @Test
    fun dataStoreSqliteAndRoomWork() = runTest {
        val tempDir = FileSystem.SYSTEM_TEMPORARY_DIRECTORY / "androidx-mingw-consumer-${Random.nextInt()}"
        FileSystem.SYSTEM.createDirectories(tempDir)
        try {
            val prefsPath = tempDir / "test.preferences_pb"
            assertEquals("hello-mingw", ConsumerSmoke.roundTripDataStore(prefsPath))

            val dbPath = (tempDir / "test.db").toString()
            assertEquals("podaura", ConsumerSmoke.roundTripSqlite(dbPath))

            assertEquals("room_master_table", ConsumerSmoke.roomMasterTable())
        } finally {
            FileSystem.SYSTEM.deleteRecursively(tempDir)
        }
    }
}
