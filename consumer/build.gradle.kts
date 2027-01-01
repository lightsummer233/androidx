plugins {
    kotlin("multiplatform") version "2.5.0"
}

val redirectedRoots = mapOf(
    "androidx.datastore:datastore" to "1.3.0",
    "androidx.datastore:datastore-core" to "1.3.0",
    "androidx.datastore:datastore-core-okio" to "1.3.0",
    "androidx.datastore:datastore-preferences" to "1.3.0",
    "androidx.datastore:datastore-preferences-core" to "1.3.0",
    "androidx.sqlite:sqlite" to "2.7.1",
    "androidx.sqlite:sqlite-async" to "2.7.1",
    "androidx.sqlite:sqlite-framework" to "2.7.1",
    "androidx.sqlite:sqlite-bundled" to "2.7.1",
    "androidx.room3:room3-common" to "3.0.3",
    "androidx.room3:room3-runtime" to "3.0.3",
    "androidx.room3:room3-paging" to "3.0.3",
    "androidx.room3:room3-migration" to "3.0.3",
    "androidx.room3:room3-testing" to "3.0.3",
)

configurations.configureEach {
    resolutionStrategy.dependencySubstitution {
        redirectedRoots.forEach { (coord, ver) ->
            substitute(module(coord)).using(module("moe.awainatsu.$coord:$ver"))
        }
    }
}

kotlin {
    jvm()
    macosArm64()
    iosArm64()
    linuxX64()
    mingwX64()

    sourceSets {
        commonMain.dependencies {
            implementation("androidx.datastore:datastore-preferences:1.3.0")
            implementation("androidx.sqlite:sqlite-bundled:2.7.1")
            implementation("androidx.room3:room3-runtime:3.0.3")
            implementation("androidx.room3:room3-paging:3.0.3")
            implementation("org.jetbrains.kotlinx:kotlinx-coroutines-core:1.11.0")
            implementation("com.squareup.okio:okio:3.19.0")
        }
        commonTest.dependencies {
            implementation(kotlin("test"))
            implementation("org.jetbrains.kotlinx:kotlinx-coroutines-test:1.11.0")
        }
    }
}
