plugins {
    java
    id("com.gradleup.shadow") version "9.0.0"
}

group = "ink.ziip.hammer"
version = "1.0.0"

repositories {
    for (root in listOf("/servers/test/libraries", "/servers/innova/libraries",
            "${System.getProperty("user.home")}/.m2/repository")) {
        maven {
            url = uri(root)
            // Server installs often contain only the artifact.
            metadataSources { artifact() }
        }
    }
    maven("https://repo.papermc.io/repository/maven-public/") {
        content { includeGroup("io.papermc.paper") }
    }
    maven("https://hub.spigotmc.org/nexus/content/repositories/snapshots/") {
        content { includeGroup("org.spigotmc") }
    }
    maven("https://repo.codemc.io/repository/maven-public/") {
        content { includeGroup("com.github.retrooper") }
    }
    maven("https://repo.extendedclip.com/releases/") {
        content { includeGroup("me.clip") }
    }
    maven("https://repo.dmulloy2.net/repository/public/") {
        content { includeGroup("com.comphenix.protocol") }
    }
    maven("https://repo.opencollab.dev/maven-snapshots/") {
        content { includeGroup("org.geysermc.floodgate") }
    }
    maven("https://jitpack.io") {
        content { includeGroup("com.github.ProjectKorra") }
    }
    mavenCentral()
}

java.toolchain.languageVersion.set(JavaLanguageVersion.of(25))
configurations.configureEach {
    if (isCanBeResolved) attributes.attribute(TargetJvmVersion.TARGET_JVM_VERSION_ATTRIBUTE, 25)
}
tasks.withType<JavaCompile>().configureEach {
    options.encoding = "UTF-8"
    options.release.set(21)
}

// Server APIs are available to tests and never included in the distribution.
val provided by configurations.creating {
    isCanBeResolved = false
    isCanBeConsumed = false
    isTransitive = false
}
configurations.compileOnly { extendsFrom(provided) }
configurations.testImplementation { extendsFrom(provided) }
val paperVersion = providers.gradleProperty("paperVersion").getOrElse("26.4.1.build.76-alpha")
dependencies {
    provided("io.papermc.paper:paper-api:$paperVersion") { isTransitive = false }
    provided("net.kyori:adventure-api:5.2.0") { isTransitive = false }
    provided("net.kyori:adventure-key:5.2.0") { isTransitive = false }
    provided("net.kyori:adventure-text-minimessage:5.2.0") { isTransitive = false }
    provided("net.kyori:examination-api:1.3.0") { isTransitive = false }
    provided("net.kyori:examination-string:1.3.0") { isTransitive = false }
    provided("org.jetbrains:annotations:26.1.0") { isTransitive = false }
    provided("org.jspecify:jspecify:1.0.1") { isTransitive = false }
    provided("com.google.guava:guava:33.6.0-jre") { isTransitive = false }
    provided("net.md-5:bungeecord-api:1.21-R0.4") { isTransitive = false }
    provided("net.md-5:bungeecord-chat:1.21-R0.4") { isTransitive = false }
    implementation("com.google.code.gson:gson:2.11.0") { isTransitive = false }
    implementation("com.h2database:h2:2.4.240") { isTransitive = false }
    implementation("org.hsqldb:hsqldb:2.7.4") { isTransitive = false }
    implementation("org.lz4:lz4-java:1.8.0") { isTransitive = false }
}

tasks.processResources { exclude("**/__pycache__/**", "**/*.pyc") }
tasks.jar { enabled = false }
tasks.shadowJar {
    archiveClassifier.set("")
    manifest.attributes["Main-Class"] = "ink.ziip.hammer.migrate.Main"
    relocate("org.hsqldb", "ink.ziip.hammer.migrate.lib.hsqldb")
    filesMatching("META-INF/services/**") { duplicatesStrategy = DuplicatesStrategy.INCLUDE }
    mergeServiceFiles()
    exclude("META-INF/*.SF", "META-INF/*.RSA", "META-INF/*.DSA",
        "module-info.class", "META-INF/versions/*/module-info.class")
}
tasks.assemble { dependsOn(tasks.shadowJar) }

val regressions by tasks.registering(Exec::class) {
    dependsOn(tasks.shadowJar)
    environment("PYTHONDONTWRITEBYTECODE", "1")
    environment("HAMMERMIGRATE_JAR", tasks.shadowJar.get().archiveFile.get().asFile.absolutePath)
    commandLine("python3", "-m", "unittest", "discover", "-s", "tests", "-v")
}
tasks.test { dependsOn(regressions) }
