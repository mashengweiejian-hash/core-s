"""Build a reproducible local VSIX from an explicit, dependency-free file list."""
import argparse
import hashlib
import io
import json
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZIP_STORED, ZipFile, ZipInfo

SOURCE = Path(__file__).resolve().parents[2] / "editors/vscode"
FILES = ("package.json", "extension.js", "client.js", "README.md", "LICENSE")
MANIFEST = "extension.vsixmanifest"
TYPES = "[Content_Types].xml"
VSX = "http://schemas.microsoft.com/developer/vsx-schema/2011"
OPC = "http://schemas.openxmlformats.org/package/2006/content-types"
ASSETS = {
    "Microsoft.VisualStudio.Code.Manifest": "package.json",
    "Microsoft.VisualStudio.Services.Content.Details": "README.md",
    "Microsoft.VisualStudio.Services.Content.License": "LICENSE",
}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def read(name):
    path = SOURCE / name
    require(path.is_file() and not path.is_symlink(), "Missing or redirected extension input")
    data = path.read_bytes()
    require(data.decode("utf-8").strip() and b"\r" not in data, "Expected nonempty UTF-8 / LF")
    return data


def metadata():
    pkg = json.loads(read("package.json"))
    lock = json.loads(read("package-lock.json"))
    require(pkg["name"] == pkg["publisher"] == "core-s" and pkg["version"] == "1.0.0",
            "Unexpected package identity")
    require(pkg["main"] == "./extension.js" and pkg["extensionKind"] == ["ui"],
            "Unexpected extension entrypoint")
    require(not any(k in pkg for k in ("scripts", "dependencies", "devDependencies",
                                       "optionalDependencies", "peerDependencies",
                                       "extensionDependencies", "extensionPack")),
            "The editor client has no scripts or dependencies")
    rules = pkg["contributes"]["configuration"]["properties"]["coreS.rules"]
    require(rules["default"] == "v1.0" and rules["enum"] == ["v0.8", "v1.0"]
            and rules["scope"] == "machine", "Unexpected rules selection")
    root = {k: pkg[k] for k in ("name", "version", "license", "engines")}
    require(lock["lockfileVersion"] == 3 and lock["packages"] == {"": root}
            and lock["name"] == pkg["name"] and lock["version"] == pkg["version"],
            "Unexpected lockfile contents")
    require(pkg["capabilities"]["untrustedWorkspaces"]["supported"] == "limited"
            and "coreS.executable" in pkg["capabilities"]["untrustedWorkspaces"]["restrictedConfigurations"]
            and pkg["contributes"]["configuration"]["properties"]["coreS.executable"]["scope"] == "machine",
            "Unsafe trust or configuration scope")
    return pkg


def xml(root):
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def manifest(pkg):
    doc = ET.Element("PackageManifest", Version="2.0.0", xmlns=VSX)
    meta = ET.SubElement(doc, "Metadata")
    ET.SubElement(meta, "Identity", Language="en-US", Id=pkg["name"], Version=pkg["version"],
                  Publisher=pkg["publisher"])
    ET.SubElement(meta, "DisplayName").text = pkg["displayName"]
    ET.SubElement(meta, "Description").text = pkg["description"]
    ET.SubElement(meta, "Categories").text = ",".join(pkg["categories"])
    ET.SubElement(meta, "License").text = "extension/LICENSE"
    props = ET.SubElement(meta, "Properties")
    ET.SubElement(props, "Property", Id="Microsoft.VisualStudio.Code.Engine",
                  Value=pkg["engines"]["vscode"])
    ET.SubElement(props, "Property", Id="Microsoft.VisualStudio.Code.ExtensionKind", Value="ui")
    ET.SubElement(ET.SubElement(doc, "Installation"), "InstallationTarget",
                  Id="Microsoft.VisualStudio.Code")
    ET.SubElement(doc, "Dependencies")
    assets = ET.SubElement(doc, "Assets")
    for kind, name in ASSETS.items():
        ET.SubElement(assets, "Asset", Type=kind, Path="extension/" + name, Addressable="true")
    return xml(doc)


def types():
    doc = ET.Element("Types", xmlns=OPC)
    for ext, mime in (("vsixmanifest", "text/xml"), ("json", "application/json"),
                      ("js", "application/javascript"), ("md", "text/markdown")):
        ET.SubElement(doc, "Default", Extension=ext, ContentType=mime)
    ET.SubElement(doc, "Override", PartName="/extension/LICENSE", ContentType="text/plain")
    return xml(doc)


def build(pkg):
    # Fixed ASCII names, order, modes and DOS time. Stored entries remove zlib
    # version differences and never inherit local user names or file metadata.
    parts = {MANIFEST: manifest(pkg), TYPES: types()}
    parts.update(("extension/" + name, read(name)) for name in FILES)
    buf = io.BytesIO()
    with ZipFile(buf, "w", compression=ZIP_STORED) as archive:
        for name, body in sorted(parts.items()):
            info = ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, body)
    return buf.getvalue()


def verify(raw, pkg, *, reproduce=True):
    require(not reproduce or raw == build(pkg), "Candidate differs from reproducible package")
    with ZipFile(io.BytesIO(raw)) as archive:
        expected = {MANIFEST, TYPES, *("extension/" + name for name in FILES)}
        require(archive.namelist() == sorted(expected) and archive.testzip() is None,
                "Unexpected or damaged VSIX entries")
        for name in FILES:
            require(archive.read("extension/" + name) == read(name), "Extension payload mismatch")
        doc = ET.fromstring(archive.read(MANIFEST))
        ns = {"v": VSX}
        identity = doc.find("v:Metadata/v:Identity", ns)
        require(identity is not None and identity.get("Id") == pkg["name"]
                and identity.get("Version") == pkg["version"]
                and identity.get("Publisher") == pkg["publisher"], "Identity mismatch")
        assets = {x.get("Type"): x.get("Path") for x in doc.findall("v:Assets/v:Asset", ns)}
        require(assets == {k: "extension/" + v for k, v in ASSETS.items()}, "Asset mismatch")
        require(ET.fromstring(archive.read(TYPES)).tag == "{" + OPC + "}Types",
                "Invalid OPC content types")
    return hashlib.sha256(raw).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--out", type=Path, help="Directory for a fresh VSIX and SHA256SUMS")
    mode.add_argument("--verify", type=Path, help="Check an existing VSIX against this checkout")
    args = parser.parse_args()
    pkg = metadata()
    name = f"{pkg['name']}-{pkg['version']}.vsix"
    if args.verify:
        require(args.verify.name == name and not args.verify.is_symlink(), "Unexpected VSIX path")
        digest = verify(args.verify.read_bytes(), pkg)
    else:
        raw = build(pkg)
        digest = verify(raw, pkg)
        args.out.mkdir(parents=True, exist_ok=True)
        archive = args.out / name
        sums = args.out / "SHA256SUMS"
        require(not archive.exists() and not sums.exists(), "Output already exists")
        with archive.open("xb") as f:
            f.write(raw)
        require(archive.read_bytes() == raw, "On-disk VSIX mismatch")
        with sums.open("xb") as f:
            f.write(f"{digest}  {name}\n".encode("ascii"))
    print(f"{digest}  {name}")


if __name__ == "__main__":
    main()
