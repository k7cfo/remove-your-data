<!-- SOM-DOC-10974-v1.0.0 -->
<!-- Ghost Catalog: SOM-DOC-10974 | remove-your-data fork catalog (plugin-baseline) | SoMaCoSF -->
<!-- SPDX-License-Identifier: Apache-2.0 -->

# Ghost Catalog: this fork

SoMaCoSF's fork of this repository (SoMaCoSF/remove-your-data) exists for one purpose: the
`plugin-baseline` branch carries the disclosed patch queue the
Remove Your Data Omarchy plugin runs against, one commit per
upstream pull request, so the baseline is reproducible and each
patch can graduate out as it merges upstream.

SoMaCoSF catalogs every file it authors (the Ghost Catalog,
SOM-DOC series). Files in this repository are authored by Nick
Newsom and Fred Nix, so they are cataloged **by reference only**:
their contents are never stamped or edited by the catalog, and the
diff against upstream stays exactly what it claims to be.

```mermaid
flowchart TD
  UP["upstream master<br/>k7cfo/remove-your-data @ e5d69b2"] --> BASE["plugin-baseline<br/>10 patch commits"]
  BASE --> REC["SOM-DOC-10971<br/>PATCHES.md, in the plugin repo"]
  BASE --> ENG["the plugin's installed engine<br/>SoMaCoSF/omarchy-remove-your-data"]
```

## Entries

| Stamp | What | Where |
|---|---|---|
| SOM-DOC-10974 | This catalog | GHOST-CATALOG.md, branch plugin-baseline |
| SOM-DOC-10971 | The patch queue record: which PRs, applied or dropped, and why | docs/PATCHES.md in SoMaCoSF/omarchy-remove-your-data |
| SOM-DOC-10968 | Anatomy of the upstream engine | Harvest record, SoMaCoSF estate |
| SOM-DOC-10969 | Analysis of the Nix PR campaign (#25–#81) | Harvest record, SoMaCoSF estate |

The plugin itself is cataloged at SOM-DOC-10974 in its own
repository, SoMaCoSF/omarchy-remove-your-data (docs/CATALOG.md).
