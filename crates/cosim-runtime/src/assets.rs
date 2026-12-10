// SPDX-License-Identifier: Apache-2.0

//! Checks for local input files referenced by a topology.

use std::collections::BTreeSet;
use std::fs;
use std::io::ErrorKind;
use std::path::{Path, PathBuf};

use anyhow::{Context, Result, ensure};
use cosim_topology::Topology;

use crate::images::ImageState;

/// Checks boot images, disks, device configuration and PCI option ROMs.
pub fn check_assets(topology: &Topology) -> Result<()> {
    check(topology, &BTreeSet::new())
}

/// Checks local input files, skipping root disks and kernels belonging to
/// image recipes that have not been built yet (used by `cosim run --dry-run`).
pub fn check_assets_allowing_unready_images(
    topology: &Topology,
    images: &[ImageState],
) -> Result<()> {
    let mut skipped = BTreeSet::new();
    for image in images {
        if image.status != "ready" {
            skipped.insert(image.disk.clone());
            if let Some(kernel) = &image.kernel {
                skipped.insert(kernel.clone());
            }
        }
    }
    check(topology, &skipped)
}

fn check(topology: &Topology, skipped: &BTreeSet<PathBuf>) -> Result<()> {
    for machine in &topology.machines {
        let check = || -> Result<()> {
            if let Some(boot) = &machine.vhost.boot {
                for path in std::iter::once(&boot.kernel).chain(&boot.initrd) {
                    if !skipped.contains(path) {
                        file(path, "boot image")?;
                    }
                }
            }
            for disk in &machine.vhost.disks {
                if skipped.contains(&disk.source) {
                    continue;
                }
                match fs::symlink_metadata(&disk.source) {
                    Ok(_) => file(&disk.source, "disk source")?,
                    Err(error) if error.kind() == ErrorKind::NotFound => {
                        ensure!(
                            disk.create.is_some(),
                            "missing disk {}",
                            disk.source.display()
                        );
                        let parent = disk.source.parent().context("disk has no parent")?;
                        ensure!(
                            parent.is_dir(),
                            "missing disk directory {}",
                            parent.display()
                        );
                    }
                    Err(error) => {
                        return Err(error)
                            .with_context(|| format!("inspect {}", disk.source.display()));
                    }
                }
            }
            for device in &machine.devices {
                if let Some(rom) = &device.pci.rom {
                    file(rom, "PCI option ROM")?;
                }
                let inputs = [
                    device.adapter.entry.as_deref(),
                    device.adapter.config.as_deref(),
                    device.adapter.model_file.as_deref(),
                ];
                for config in inputs.into_iter().flatten() {
                    file(config, "device configuration")?;
                }
            }
            Ok(())
        };
        check().with_context(|| format!("machine {}", machine.id))?;
    }
    Ok(())
}

fn file(path: &Path, what: &str) -> Result<()> {
    ensure!(path.is_file(), "missing {what} {}", path.display());
    fs::File::open(path).with_context(|| format!("read {what} {}", path.display()))?;
    Ok(())
}
