// SPDX-License-Identifier: Apache-2.0

//! Device recipes compose device identity, backend defaults and simulator inputs.

use std::collections::BTreeMap;
use std::fs;
use std::path::{Component, Path, PathBuf};

use anyhow::{Context, Result, ensure};
use schemars::JsonSchema;
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};

use crate::loader::merge;
use crate::model::DiskFormat;
use crate::raw;
use crate::size::ByteSize;

/// Runtime metadata read from `resources/images/recipes/<id>/recipe.toml`.
#[derive(Clone, Debug, Eq, PartialEq, Serialize)]
pub struct ImageSpec {
    /// Five-part recipe identifier.
    pub id: String,
    /// Linux distribution name.
    pub distribution: String,
    /// Distribution release.
    pub release: String,
    /// Guest CPU architecture (`x86_64`, `aarch64`, or `riscv64`).
    pub architecture: String,
    /// Software stack name.
    pub software: String,
    /// Software stack version.
    pub software_release: String,
    /// Format of the built root disk image.
    pub disk_format: DiskFormat,
    /// Optional direct-boot kernel filename inside the image bundle.
    pub kernel_file: Option<String>,
    /// All non-disk result filenames expected inside the image bundle.
    pub result_files: Vec<String>,
    /// Output bundle directory under `<workspace>/build/images/<id>`.
    pub artifact_directory: PathBuf,
}

#[derive(Deserialize)]
struct RawImageRecipe {
    schema: u32,
    provision: RawImageProvision,
    #[serde(default)]
    result: RawImageResult,
}

#[derive(Deserialize)]
struct RawImageProvision {
    disk_format: DiskFormat,
}

#[derive(Default, Deserialize)]
struct RawImageResult {
    kernel: Option<String>,
    #[serde(default)]
    files: Vec<RawImageResultFile>,
}

#[derive(Deserialize)]
struct RawImageResultFile {
    name: String,
}

/// Reads the runtime bundle contract of an image recipe without invoking Python.
pub fn load_image_recipe(workspace: &Path, identifier: &str) -> Result<ImageSpec> {
    let rel = relative(identifier, 5).context("image recipe id")?;
    let parts: Vec<&str> = identifier.split('/').collect();
    let (distribution, release, architecture, software, software_release) =
        (parts[0], parts[1], parts[2], parts[3], parts[4]);
    ensure!(
        matches!(architecture, "x86_64" | "aarch64" | "riscv64"),
        "unsupported image recipe architecture: {architecture}"
    );
    let root = workspace.join("resources/images/recipes");
    let recipe_file = root.join(&rel).join("recipe.toml");
    let raw: RawImageRecipe = read(&root, &recipe_file)?;
    ensure!(
        raw.schema == 2,
        "unsupported image recipe schema {} in {}",
        raw.schema,
        recipe_file.display()
    );
    let mut result_files = Vec::with_capacity(raw.result.files.len());
    for file in raw.result.files {
        relative(&file.name, 1).context("image recipe result file")?;
        result_files.push(file.name);
    }
    if let Some(kernel) = &raw.result.kernel {
        relative(kernel, 1).context("image recipe result kernel")?;
        ensure!(
            result_files.iter().any(|name| name == kernel),
            "image recipe result.kernel {kernel:?} must be listed in result.files"
        );
    }
    Ok(ImageSpec {
        id: identifier.to_owned(),
        distribution: distribution.to_owned(),
        release: release.to_owned(),
        architecture: architecture.to_owned(),
        software: software.to_owned(),
        software_release: software_release.to_owned(),
        disk_format: raw.provision.disk_format,
        kernel_file: raw.result.kernel,
        result_files,
        artifact_directory: workspace.join("build/images").join(rel),
    })
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Identity {
    schema: u32,
    pci: Map<String, Value>,
    #[serde(default)]
    compute: crate::model::Compute,
    #[serde(default)]
    guest: RawDeviceGuest,
}

#[derive(Default, Deserialize)]
#[serde(deny_unknown_fields)]
struct RawDeviceGuest {
    initialize: Option<String>,
    #[serde(default)]
    files: BTreeMap<String, String>,
    #[serde(default)]
    unset: Vec<String>,
}

#[derive(Debug, Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub(crate) struct Backend {
    simulator: String,
    kind: String,
    model: String,
    ready_log: String,
    runtime: BackendRuntime,
    defaults: Value,
    requirements: Requirements,
    parameters: BTreeMap<String, Parameter>,
    #[serde(default)]
    checks: crate::model::ModelChecks,
}

#[derive(Debug, Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
struct BackendRuntime {
    command: String,
}

#[derive(Debug, Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
struct Requirements {
    memory_map: bool,
    regions: BTreeMap<String, Region>,
}

#[derive(Debug, Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
struct Region {
    power_of_two: bool,
}

#[derive(Debug, Deserialize, JsonSchema)]
#[serde(tag = "type", rename_all = "kebab-case", deny_unknown_fields)]
enum Parameter {
    Integer { default: u64, min: u64, max: u64 },
    StringList { default: Vec<String> },
}

impl Parameter {
    fn default_value(&self) -> Value {
        match self {
            Self::Integer { default, .. } => json!(default),
            Self::StringList { default } => json!(default),
        }
    }

    fn check(&self, value: &Value, name: &str) -> Result<()> {
        let valid = match self {
            Self::Integer { min, max, .. } => {
                value.as_u64().is_some_and(|n| (*min..=*max).contains(&n))
            }
            Self::StringList { .. } => value
                .as_array()
                .is_some_and(|items| items.iter().all(Value::is_string)),
        };
        ensure!(valid, "invalid recipe parameter {name}: {value}");
        Ok(())
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Simulator {
    schema: u32,
    source: Source,
    build: Build,
    runtime: Runtime,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Source {
    path: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
#[expect(dead_code, reason = "build fields are consumed by the host builder")]
struct Build {
    entry: String,
    config: String,
    binary: String,
    files: Option<Vec<String>>,
    arguments: Option<Vec<String>>,
    inputs: Option<Vec<String>>,
    output: Option<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Runtime {
    entry: Option<String>,
    binary: Option<String>,
    #[expect(dead_code, reason = "consumed by host/CI runtime restoration")]
    #[serde(default)]
    needs_source: bool,
    #[serde(default)]
    shutdown: crate::model::ShutdownMode,
}

fn normalize_arch(value: &str) -> String {
    match value.to_ascii_lowercase().as_str() {
        "arm64" => "aarch64".to_owned(),
        "amd64" => "x86_64".to_owned(),
        other => other.to_owned(),
    }
}

/// Loads one backend and validates the final instance after template expansion.
/// The returned kind uses the existing generic command renderer.
pub(crate) fn expand(
    value: &mut Value,
    resources: &Path,
    workspace: &Path,
    memory_map: bool,
) -> Result<Option<(String, raw::Kind)>> {
    let Some(identifier) = value
        .get("recipe")
        .and_then(Value::as_str)
        .map(str::to_owned)
    else {
        return Ok(None);
    };
    let recipe_path = relative(&identifier, 3).context("device recipe")?;
    let root = resources.join("devices");
    let config = contained(&root, &root.join(recipe_path).with_extension("yaml"))?;
    let directory = config.parent().context("device recipe directory")?;
    let document = crate::loader::read_document(&config)?;
    let backend = document.recipe.context("device YAML requires recipe")?;
    let identity: Identity = read(&root, &directory.join("device.toml"))?;
    ensure!(identity.schema == 1, "unsupported device identity schema");
    ensure!(
        !backend.requirements.memory_map || memory_map,
        "device recipe {identifier} requires vhost.memory_map"
    );
    let simulator_path = relative(&backend.simulator, 1).context("simulator recipe")?;
    let simulator_root = resources.join("simulators");
    let simulator_dir = contained(&simulator_root, &simulator_root.join(simulator_path))?;
    let simulator: Simulator = read(&simulator_dir, &simulator_dir.join("recipe.toml"))?;
    ensure!(simulator.schema == 1, "unsupported simulator recipe schema");
    relative(&simulator.source.path, 0).context("simulator source")?;
    relative(&simulator.build.config, 1).context("simulator build config")?;
    relative(&simulator.build.binary, 1).context("simulator binary")?;
    contained(
        &simulator_dir,
        &simulator_dir.join(relative(&simulator.build.entry, 1).context("build entry")?),
    )?;
    let entry = simulator
        .runtime
        .entry
        .as_deref()
        .map(|name| {
            contained(
                &simulator_dir,
                &simulator_dir.join(relative(name, 1).context("simulator entry")?),
            )
        })
        .transpose()?;
    let model_file = contained(
        directory,
        &directory.join(relative(&backend.model, 1).context("device model")?),
    )?;
    let default_arch = match std::env::var("COSIM_HOST_ARCH") {
        Ok(arch) if !arch.is_empty() => normalize_arch(&arch),
        _ => normalize_arch(std::env::consts::ARCH),
    };
    let host_arch = value
        .get("host_arch")
        .and_then(Value::as_str)
        .map(normalize_arch)
        .unwrap_or(default_arch);
    ensure!(
        matches!(host_arch.as_str(), "x86_64" | "aarch64"),
        "host_arch must be x86_64 or aarch64"
    );
    let output = if let Some(output) = &simulator.build.output {
        let path = relative(output, 0).context("simulator output")?;
        ensure!(
            path.starts_with("build") && path.components().count() > 1,
            "simulator output must stay under build/"
        );
        workspace.join(path)
    } else {
        workspace
            .join("build")
            .join(&backend.simulator)
            .join(&host_arch)
            .join(&simulator.build.config)
    };
    let filename = simulator.build.binary.replace("{host_arch}", &host_arch);
    let binary = output.join(relative(&filename, 1).context("simulator binary")?);
    let launch_binary = match simulator.runtime.binary.as_deref() {
        Some(name) => {
            ensure!(
                !name.is_empty() && !name.contains('\0'),
                "simulator runtime binary must be nonempty text without NUL"
            );
            json!(name)
        }
        None => json!(binary),
    };
    let expected_pci = backend.defaults.get("pci").cloned();
    for (name, parameter) in &backend.parameters {
        parameter.check(&parameter.default_value(), name)?;
    }
    let defaults = backend
        .parameters
        .iter()
        .map(|(name, parameter)| (name.clone(), parameter.default_value()))
        .collect::<Map<_, _>>();
    let expected_checks = serde_json::to_value(&backend.checks)?;
    let initialize = identity
        .guest
        .initialize
        .as_deref()
        .map(|name| {
            contained(
                directory,
                &directory.join(relative(name, 1).context("device guest initialize")?),
            )
        })
        .transpose()?;
    let mut guest_files = BTreeMap::new();
    for (name, source) in &identity.guest.files {
        relative(name, 1).context("device guest file name")?;
        let rel = relative(source, 0).context("device guest file path")?;
        let local = directory.join(&rel);
        let resolved = if local.exists() {
            contained(directory, &local)?
        } else {
            workspace.join(&rel)
        };
        guest_files.insert(name.clone(), resolved);
    }
    let expected_guest = serde_json::to_value(&crate::model::DeviceGuest {
        initialize,
        files: guest_files,
        unset: identity.guest.unset,
    })?;
    let expected_compute = serde_json::to_value(&identity.compute)?;
    let expected_shutdown = serde_json::to_value(simulator.runtime.shutdown)?;
    let mut base = json!({"kind": backend.kind, "entry": entry, "config": config, "model_file": model_file, "checks": expected_checks.clone(), "ready_log": backend.ready_log,
        "compute": expected_compute.clone(), "guest": expected_guest.clone(), "shutdown": expected_shutdown.clone(),
        "runtime": {"binary": launch_binary, "env": {"COSIM_SIMULATOR_BINARY": binary}}, "args": defaults, "pci": identity.pci});
    merge(&mut base, backend.defaults);
    merge(&mut base, value.take());
    ensure!(
        base.get("entry") == Some(&json!(entry))
            && base.get("config") == Some(&json!(config))
            && base.get("model_file") == Some(&json!(model_file)),
        "recipe entry and model configuration cannot be replaced"
    );
    ensure!(
        base.get("checks") == Some(&expected_checks),
        "recipe checks cannot be replaced"
    );
    ensure!(
        base.get("compute") == Some(&expected_compute)
            && base.get("guest") == Some(&expected_guest)
            && base.get("shutdown") == Some(&expected_shutdown),
        "device compute, guest and simulator shutdown contracts cannot be replaced"
    );
    if entry.is_none() {
        base.as_object_mut().unwrap().remove("entry");
    }
    let args = base
        .get("args")
        .and_then(Value::as_object)
        .context("recipe args must be a mapping")?;
    for (name, value) in args {
        backend
            .parameters
            .get(name)
            .with_context(|| format!("unknown recipe parameter {name}"))?
            .check(value, name)?;
    }
    for name in backend.parameters.keys() {
        ensure!(args.contains_key(name), "missing recipe parameter {name}");
    }
    let pci = base
        .get("pci")
        .and_then(Value::as_object)
        .context("recipe pci must be a mapping")?;
    for (name, expected) in identity
        .pci
        .iter()
        .filter(|(name, _)| name.as_str() != "rom")
    {
        ensure!(
            pci.get(name) == Some(expected),
            "device PCI {name} cannot differ from device.toml"
        );
    }
    // Backend-specific PCI fields have the same fixed-identity semantics.
    if let Some(expected) = expected_pci.as_ref().and_then(Value::as_object) {
        for (name, expected) in expected {
            ensure!(
                pci.get(name) == Some(expected),
                "device PCI {name} cannot differ from backend recipe"
            );
        }
    }
    let regions = base
        .get("memory_regions")
        .cloned()
        .context("recipe requires memory_regions")?;
    let regions: Vec<raw::MemoryRegion> =
        serde_json::from_value(regions).context("recipe memory_regions")?;
    ensure!(
        regions.len() == backend.requirements.regions.len(),
        "recipe requires exactly the declared memory regions"
    );
    for region in regions {
        let rule = backend
            .requirements
            .regions
            .get(&region.name)
            .with_context(|| {
                format!(
                    "recipe requires memory regions {:?}",
                    backend.requirements.regions.keys().collect::<Vec<_>>()
                )
            })?;
        let size: ByteSize = region.size;
        ensure!(
            !rule.power_of_two || size.is_power_of_two(),
            "{} size must be a power of two",
            region.name
        );
    }
    ensure!(
        base.get("kind").and_then(Value::as_str) == Some(backend.kind.as_str()),
        "recipe kind cannot be replaced"
    );
    let command = backend.runtime.command;
    let model = serde_json::from_value(json!(backend.simulator)).context("simulator model")?;
    let kind = raw::Kind {
        role: crate::model::Role::Device,
        model,
        argv: Vec::new(),
        command: Some(command),
        max_devices: None,
        qmp: false,
    };
    *value = base;
    Ok(Some((backend.kind, kind)))
}

fn read<T: serde::de::DeserializeOwned>(root: &Path, path: &Path) -> Result<T> {
    let path = contained(root, path)?;
    let text =
        fs::read_to_string(&path).with_context(|| format!("read recipe {}", path.display()))?;
    toml::from_str(&text).with_context(|| format!("recipe {}", path.display()))
}

fn relative(value: &str, levels: usize) -> Result<PathBuf> {
    let path = Path::new(value);
    ensure!(
        !value.is_empty()
            && !value.contains('\\')
            && !path.is_absolute()
            && value
                .split('/')
                .all(|part| !matches!(part, "" | "." | ".."))
            && (levels == 0 || path.components().count() == levels)
            && path.components().all(|c| matches!(c, Component::Normal(_))),
        "expected a {levels}-level relative recipe path: {value}"
    );
    Ok(path.to_path_buf())
}

fn contained(root: &Path, path: &Path) -> Result<PathBuf> {
    let root = fs::canonicalize(root).with_context(|| format!("recipe root {}", root.display()))?;
    let path = fs::canonicalize(path).with_context(|| format!("recipe path {}", path.display()))?;
    ensure!(
        path.starts_with(&root),
        "recipe path escapes {}",
        root.display()
    );
    Ok(path)
}
