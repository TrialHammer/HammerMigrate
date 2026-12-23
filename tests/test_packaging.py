"""Distribution contract shared by the CLI, Paper and BungeeCord."""

import os
import re
import unittest
import zipfile


@unittest.skipUnless(os.environ.get("HAMMERMIGRATE_JAR"), "Requires packaged JAR")
class PackagingTests(unittest.TestCase):
    def test_platform_entrypoints_and_relocated_drivers(self):
        with zipfile.ZipFile(os.environ["HAMMERMIGRATE_JAR"]) as jar:
            files = set(jar.namelist())
            manifest = jar.read("META-INF/MANIFEST.MF").decode().splitlines()
            self.assertIn("Main-Class: ink.ziip.hammer.migrate.Main", manifest)
            for descriptor in ("plugin.yml", "bungee.yml"):
                entry = re.search(r"^main: (\S+)", jar.read(descriptor).decode(), re.M)
                self.assertIsNotNone(entry)
                self.assertIn(entry[1].replace(".", "/") + ".class", files)
            drivers = set(jar.read("META-INF/services/java.sql.Driver").decode().split())
            self.assertEqual(
                {"org.h2.Driver", "ink.ziip.hammer.migrate.lib.hsqldb.jdbc.JDBCDriver"},
                drivers,
            )
            for driver in drivers:
                self.assertIn(driver.replace(".", "/") + ".class", files)
            self.assertFalse(any(path.startswith(("org/hsqldb/", "net/md_5/", "org/bukkit/"))
                                 or path.endswith(("module-info.class", ".pyc", ".SF", ".RSA", ".DSA"))
                                 for path in files))
