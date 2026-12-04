// SPDX-License-Identifier: Apache-2.0

//! Resolves vHost image recipes against built image bundles on disk.

use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::{Component, Path, PathBuf};

use anyhow::{Context, Result, bail, ensure};
use cosim_topology::{DiskFormat, ImageSpec, Topology};
use serde::{Deserialize, Serialize};

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct ImageState {
    pub recipe: RecipeSummary,
    pub status: String,
    pub input_key: Option<String>,
    pub disk_sha256: Option<String>,
    pub built_at: Option<String>,
    pub artifact_directory: PathBuf,
    pub disk: PathBuf,
    pub disk_format: DiskFormat,
    pub kernel: Option<PathBuf>,
    pub reasons: Vec<String>,
    pub commands: Vec<Vec<String>>,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct RecipeSummary {
    pub id: String,
    pub distribution: String,
    pub release: String,
    pub architecture: String,
    pub software: String,
    pub software_release: String,
}

#[derive(Deserialize)]
struct BundleManifest {
    schema: u32,
    recipe: String,
    input_key: String,
    disk_format: DiskFormat,
    files: BTreeMap<String, BundleFile>,
    #[serde(default)]
    built_at: Option<String>,
}

struct BundleProvenance {
    input_key: String,
    disk_sha256: String,
    built_at: Option<String>,
}

#[derive(Deserialize)]
struct BundleFile {
    sha256: String,
    size: u64,
}

/// Inspects selected recipes and adds each result to its owning vHost.
///
/// When `require_ready` is true, every selected image bundle must already be
/// built and valid on disk; `cosim` never invokes Packer from inside a run.
pub fn prepare_image_recipes(
    topology: &mut Topology,
    workspace: &Path,
    require_ready: bool,
) -> Result<Vec<ImageState>> {
    let mut states = Vec::new();
    for machine in &mut topology.machines {
        let Some(recipe) = machine
            .vhost
            .image
            .as_ref()
            .map(|image| image.recipe.clone())
        else {
            continue;
        };
        let state = inspect_recipe(workspace, &recipe)?;
        if require_ready {
            ensure!(
                state.status == "ready",
                "image recipe {} is not ready ({}); run `just build-image {}`",
                recipe,
                state.reasons.join("; "),
                recipe
            );
        }
        cosim_topology::materialize_image_recipe(
            &mut machine.vhost,
            state.kernel.clone(),
            state.disk.clone(),
            state.disk_format,
        )?;
        states.push(state);
    }
    Ok(states)
}

/// Inspects an image recipe and its local bundle without creating files or
/// spawning external tools.
pub fn inspect_recipe(workspace: &Path, recipe: &str) -> Result<ImageState> {
    let spec = cosim_topology::load_image_recipe(workspace, recipe)?;
    let directory = spec.artifact_directory.clone();
    let disk = directory.join("disk");
    let kernel = spec.kernel_file.as_ref().map(|name| directory.join(name));
    let (status, input_key, disk_sha256, built_at, reasons) = match check_bundle(&spec) {
        Ok(provenance) => (
            "ready".to_owned(),
            Some(provenance.input_key),
            Some(provenance.disk_sha256),
            provenance.built_at,
            Vec::new(),
        ),
        Err(reason) => {
            let status = if directory.exists() || directory.is_symlink() {
                "invalid"
            } else {
                "missing"
            };
            (
                status.to_owned(),
                None,
                None,
                None,
                vec![format!("{reason:#}")],
            )
        }
    };
    Ok(ImageState {
        recipe: RecipeSummary {
            id: spec.id.clone(),
            distribution: spec.distribution,
            release: spec.release,
            architecture: spec.architecture,
            software: spec.software,
            software_release: spec.software_release,
        },
        status,
        input_key,
        disk_sha256,
        built_at,
        artifact_directory: directory,
        disk,
        disk_format: spec.disk_format,
        kernel,
        reasons,
        commands: vec![vec!["just".to_owned(), "build-image".to_owned(), spec.id]],
    })
}

fn check_bundle(spec: &ImageSpec) -> Result<BundleProvenance> {
    let directory = &spec.artifact_directory;
    let metadata = fs::symlink_metadata(directory)
        .with_context(|| format!("missing image bundle: {}", directory.display()))?;
    ensure!(
        metadata.is_dir(),
        "image bundle must be a regular directory: {}",
        directory.display()
    );
    let manifest_path = directory.join("manifest.json");
    let text = fs::read_to_string(&manifest_path)
        .with_context(|| format!("read image manifest {}", manifest_path.display()))?;
    let manifest: BundleManifest = serde_json::from_str(&text)
        .with_context(|| format!("parse image manifest {}", manifest_path.display()))?;
    ensure!(
        manifest.schema == 1 && manifest.recipe == spec.id,
        "invalid image manifest: {}",
        manifest_path.display()
    );
    ensure!(
        !manifest.input_key.is_empty(),
        "image manifest input_key must not be empty"
    );
    ensure!(
        manifest.disk_format == spec.disk_format,
        "image manifest disk format does not match recipe"
    );
    let mut expected: BTreeSet<&str> = spec.result_files.iter().map(String::as_str).collect();
    expected.insert("disk");
    let actual: BTreeSet<&str> = manifest.files.keys().map(String::as_str).collect();
    ensure!(
        actual == expected,
        "image manifest files do not match recipe"
    );
    for (name, record) in &manifest.files {
        let path = Path::new(name);
        if path.components().count() != 1
            || !matches!(path.components().next(), Some(Component::Normal(_)))
        {
            bail!("invalid image artifact name {name:?}");
        }
        ensure!(
            !record.sha256.is_empty(),
            "invalid image checksum entry: {name}"
        );
        let file_path = directory.join(name);
        let file_meta = fs::symlink_metadata(&file_path)
            .with_context(|| format!("missing image artifact: {}", file_path.display()))?;
        ensure!(
            file_meta.is_file(),
            "image artifact is not a regular file: {}",
            file_path.display()
        );
        ensure!(
            file_meta.len() == record.size,
            "image artifact size mismatch: {name}"
        );
    }
    let disk_sha256 = manifest
        .files
        .get("disk")
        .context("image manifest missing disk entry")?
        .sha256
        .clone();
    Ok(BundleProvenance {
        input_key: manifest.input_key,
        disk_sha256,
        built_at: manifest.built_at,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    const RECIPE_ID: &str = "ubuntu/24.04/x86_64/rocm/7.0";

    fn write_recipe(workspace: &Path) {
        let dir = workspace.join("resources/images/recipes").join(RECIPE_ID);
        fs::create_dir_all(&dir).unwrap();
        fs::write(
            dir.join("recipe.toml"),
            r#"
schema = 2

[provision]
disk_format = "qcow2"

[result]
kernel = "kernel"

[[result.files]]
name = "kernel"
guest_path = "/boot/vmlinux"
"#,
        )
        .unwrap();
    }

    #[test]
    fn inspect_reports_missing_ready_and_invalid_bundles_without_python() {
        let temp = tempfile::tempdir().unwrap();
        write_recipe(temp.path());

        let missing = inspect_recipe(temp.path(), RECIPE_ID).unwrap();
        assert_eq!(missing.status, "missing");
        assert_eq!(missing.input_key, None);
        assert_eq!(
            missing.commands,
            vec![vec!["just", "build-image", RECIPE_ID]]
        );
        assert!(!missing.artifact_directory.exists());

        let bundle = missing.artifact_directory;
        fs::create_dir_all(&bundle).unwrap();
        fs::write(bundle.join("disk"), b"qcow2-bytes").unwrap();
        fs::write(bundle.join("kernel"), b"vmlinux").unwrap();
        let manifest = json!({
            "schema": 1,
            "recipe": RECIPE_ID,
            "input_key": "abc123",
            "disk_format": "qcow2",
            "built_at": "2026-12-02T14:00:00+00:00",
            "files": {
                "disk": {"sha256": "deadbeef", "size": 11},
                "kernel": {"sha256": "cafebabe", "size": 7}
            }
        });
        fs::write(bundle.join("manifest.json"), manifest.to_string()).unwrap();

        let ready = inspect_recipe(temp.path(), RECIPE_ID).unwrap();
        assert_eq!(ready.status, "ready");
        assert_eq!(ready.input_key.as_deref(), Some("abc123"));
        assert_eq!(ready.disk_sha256.as_deref(), Some("deadbeef"));
        assert_eq!(ready.built_at.as_deref(), Some("2026-12-02T14:00:00+00:00"));
        assert!(ready.reasons.is_empty());

        // Corrupt size -> invalid
        fs::write(bundle.join("disk"), b"short").unwrap();
        let invalid = inspect_recipe(temp.path(), RECIPE_ID).unwrap();
        assert_eq!(invalid.status, "invalid");
        assert_eq!(invalid.input_key, None);
        assert!(invalid.reasons[0].contains("size mismatch"));
    }
}
