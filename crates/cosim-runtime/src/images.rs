// SPDX-License-Identifier: Apache-2.0

//! Resolves vHost image recipes through the shared image bundle verifier.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::process::Command;

use anyhow::{Context, Result, ensure};
use cosim_topology::{DiskFormat, Topology};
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
    pub warnings: Vec<String>,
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

/// Inspects selected recipes and adds each result to its owning vHost.
///
/// A real launch requires an intact built bundle and refreshes its verification
/// cache when necessary. Changed build inputs produce warnings; cosim never
/// rebuilds an image during launch.
pub fn prepare_image_recipes(
    topology: &mut Topology,
    workspace: &Path,
    require_ready: bool,
) -> Result<Vec<ImageState>> {
    let mut cache: BTreeMap<String, ImageState> = BTreeMap::new();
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
        let state = match cache.get(&recipe) {
            Some(cached) => cached.clone(),
            None => {
                let inspected = inspect_recipe_with_policy(workspace, &recipe, require_ready)?;
                cache.insert(recipe.clone(), inspected.clone());
                inspected
            }
        };
        if require_ready {
            ensure!(
                state.status == "ready",
                "image recipe {} is not ready ({}); run `just build-guest-image {}`",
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

/// Reads bundle integrity and build-input warnings without writing cache files.
pub fn inspect_recipe(workspace: &Path, recipe: &str) -> Result<ImageState> {
    inspect_recipe_with_policy(workspace, recipe, false)
}

fn inspect_recipe_with_policy(
    workspace: &Path,
    recipe: &str,
    write_verification_cache: bool,
) -> Result<ImageState> {
    let mut command = Command::new("python3");
    command
        .args(["-m", "resources.images.cli", "--workspace"])
        .arg(workspace)
        .args(["inspect", recipe, "--runtime", "--json"])
        .current_dir(workspace)
        .env("PYTHONDONTWRITEBYTECODE", "1");
    if write_verification_cache {
        command.arg("--write-verification-cache");
    }
    let output = command
        .output()
        .context("start the image bundle verifier")?;
    ensure!(
        output.status.success(),
        "image bundle inspection failed: {}",
        String::from_utf8_lossy(&output.stderr).trim()
    );
    let mut state: ImageState =
        serde_json::from_slice(&output.stdout).context("decode image bundle inspection")?;
    state.commands = vec![vec![
        "just".to_owned(),
        "build-guest-image".to_owned(),
        recipe.to_owned(),
    ]];
    Ok(state)
}
