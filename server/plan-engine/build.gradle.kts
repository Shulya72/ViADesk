plugins {
    kotlin("multiplatform") version "2.1.21"
}

kotlin {
    js {
        browser()
        binaries.executable()
    }
    sourceSets.jsMain {
        kotlin.srcDir("src/main/kotlin")
        kotlin.srcDir("../../app/src/main/java")
        kotlin.include("**/PlanWorker.kt", "**/PdfVectorBrowser.kt", "**/PdfVector.kt", "**/PlanElements.kt", "**/MagicFill.kt")
    }
}
