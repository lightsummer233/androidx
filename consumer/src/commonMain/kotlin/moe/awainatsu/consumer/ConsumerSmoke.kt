package moe.awainatsu.consumer

import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.room3.Room
import androidx.sqlite.driver.bundled.BundledSQLiteDriver
import androidx.sqlite.execSQL
import kotlinx.coroutines.flow.first
import okio.FileSystem
import okio.Path

object ConsumerSmoke {
    val sampleKey = stringPreferencesKey("greeting")

    suspend fun roundTripDataStore(path: Path): String? {
        val store = PreferenceDataStoreFactory.createWithPath { path }
        store.edit { prefs -> prefs[sampleKey] = "hello-mingw" }
        return store.data.first()[sampleKey]
    }

    fun roundTripSqlite(dbPath: String): String {
        val driver = BundledSQLiteDriver()
        val conn = driver.open(dbPath)
        try {
            conn.execSQL("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
            conn.execSQL("INSERT INTO items (id, name) VALUES (1, 'podaura')")
            conn.prepare("SELECT name FROM items WHERE id = 1").use { stmt ->
                check(stmt.step())
                return stmt.getText(0)
            }
        } finally {
            conn.close()
        }
    }

    fun roomMasterTable(): String = Room.MASTER_TABLE_NAME
}
