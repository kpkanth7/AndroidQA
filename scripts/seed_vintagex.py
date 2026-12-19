"""Export a pinned VintageX test build without touching the original checkout."""
import argparse
import json
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAB = ROOT / "artifacts/shopping"
SOURCE = LAB / "vintagex"
MODEL = "app/src/main/java/com/example/vintagehaven/ui/AppViewModel.kt"
MUTATIONS = {
    "premature-confirmation": (
        'text = "Cart",',
        'text = if (cartItems.isEmpty()) "Cart" else "Order confirmed",',
    ),
    "wrong-product": (
        "cart.add(CartItem(productId, quantity.coerceIn(1, MAX_QUANTITY), selected = true))",
        "cart.add(CartItem(if (productId == 2) 1 else productId, quantity.coerceIn(1, MAX_QUANTITY), selected = true))",
    ),
    "lost-cart": (
        "cart.addAll(store.loadCart(user.phone).filter { ProductRepository.byId(it.productId) != null })",
        "// Seeded defect: skip restoring the saved cart when a session starts.",
    ),
}

NETWORK = ("catalog", "stale-catalog")


def replace_once(code, before, after):
    if code.count(before) != 1:
        raise ValueError(f"Expected one matching target: {before}")
    return code.replace(before, after)


def add_catalog(dest, stale):
    main = dest / "app/src/main"
    screens = main / "java/com/example/vintagehaven/ui/screens"
    manifest = main / "AndroidManifest.xml"
    xml = replace_once(manifest.read_text(),
        "<!-- No permissions needed: the app runs fully offline with local storage. -->",
        '<uses-permission android:name="android.permission.INTERNET" />',
    )
    xml = replace_once(xml, "<application", '<application android:networkSecurityConfig="@xml/local_catalog"')
    manifest.write_text(xml)
    config = main / "res/xml/local_catalog.xml"
    config.parent.mkdir(exist_ok=True)
    config.write_text("""<network-security-config>
    <base-config cleartextTrafficPermitted="false" />
    <domain-config cleartextTrafficPermitted="true">
        <domain>127.0.0.1</domain>
    </domain-config>
</network-security-config>
""")
    home = screens / "HomeScreen.kt"
    code = replace_once(home.read_text(),
        "    var query by rememberSaveable",
        """    Catalog { ids -> LoadedHome(ids, onProductClick) }
}

@Composable
private fun LoadedHome(ids: Set<Int>, onProductClick: (Int) -> Unit) {
    var query by rememberSaveable""",
    )
    code = replace_once(code, "remember(query) { ProductRepository.search(query) }",
                        "remember(query, ids) { ProductRepository.search(query).filter { it.id in ids } }")
    home.write_text(code)
    catalog = Path(__file__).with_name("vintagex").joinpath("Catalog.kt").read_text()
    if stale:
        # Reuse the empty result of the first attempt even after a successful retry.
        catalog = replace_once(catalog, "available = loaded", "available = if (attempt > 0) emptySet() else loaded")
    (screens / "Catalog.kt").write_text(catalog)


def export(variant):
    revision = json.loads((ROOT / "journeys/vintagex.json").read_text())["source"]
    if subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=SOURCE).decode().strip() != revision:
        raise ValueError("Use the pinned VintageX checkout")
    subprocess.run(["git", "diff", "--quiet", revision], cwd=SOURCE, check=True)
    dest = LAB / f"vintagex-{variant}"
    dest.mkdir()
    tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=SOURCE)
    for name in tracked.decode().rstrip("\0").split("\0"):
        (dest / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(SOURCE / name, dest / name)
    if variant in NETWORK:
        add_catalog(dest, variant == "stale-catalog")
    else:
        before, after = MUTATIONS[variant]
        target = MODEL
        if variant == "premature-confirmation":
            target = MODEL.replace("AppViewModel.kt", "screens/CartScreen.kt")
        (dest / target).write_text(replace_once((SOURCE / target).read_text(), before, after))
    return dest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("variant", choices=(*MUTATIONS, *NETWORK))
    print(export(parser.parse_args().variant))
