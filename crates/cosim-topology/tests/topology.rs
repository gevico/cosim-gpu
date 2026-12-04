// SPDX-License-Identifier: Apache-2.0

use std::fs;
use std::path::{Path, PathBuf};

use anyhow::Result;
use cosim_topology::{
    DeviceContext, DiskFormat, DiskMode, Machine, PageSize, Probe, Topology, VhostContext,
    VhostDevice, VhostDisk, load_with_workspace,
};
use serde_json::json;

/// A vHost kind, a device kind and a vHost template shared by test documents.
const BASE: &str = r#"
version: 1
kinds:
  vhost:
    role: vhost
    model: qemu
    max_devices: 4
    argv: ["-m", "{{ ram.size }}"]
  model:
    role: device
    model: qemu
    command: '{{ [config, socket, regions.buffer.offset | string, args.mode] | tojson }}'
templates:
  base: {kind: vhost, runtime: {binary: qemu}, memory: 64M, cpus: 1, accel: tcg, machine: q35}
"#;

fn write(root: &Path, path: &str, text: &str) -> PathBuf {
    let path = root.join(path);
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(&path, text).unwrap();
    path
}

/// Writes `lib/base.yaml` and a top-level document that imports it.
fn document(root: &Path, body: &str) -> PathBuf {
    write(root, "lib/base.yaml", BASE);
    write(
        root,
        "topology.yaml",
        &format!("version: 1\nimports: [lib/base.yaml]\n{body}"),
    )
}

/// Loads a document whose single machine uses the base vHost.
fn machine(root: &Path, vhost: &str, devices: &str) -> Result<Topology> {
    let body =
        format!("machines:\n  - id: m\n    vhost: {{use: base{vhost}}}\n    devices: {devices}\n");
    load_with_workspace(&document(root, &body), root, root)
}

fn failure(result: Result<impl std::fmt::Debug>) -> String {
    format!("{:#}", result.expect_err("the input must be rejected"))
}

fn resources() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../resources")
}

#[test]
fn gem5_recipe_resolves_simulator_and_preserves_instance_overrides() {
    let (_directory, root) = tempdir();
    let source = document(
        &root,
        r#"
machines:
  - id: m
    vhost: {use: base, memory_map: '[]'}
    devices:
      - recipe: gpu/mi300x/gem5
        id: gpu
        host_arch: aarch64
        memory_regions: [{name: vram, size: 8G}]
        args: {num_compute_units: 4}
"#,
    );
    let topology = load_with_workspace(&source, &resources(), &root).unwrap();
    let device = &topology.machines[0].devices[0];
    assert_eq!(device.id.as_str(), "gpu");
    assert_eq!(
        device.program.binary,
        root.join("build/gem5/aarch64/VEGA_X86/gem5.opt")
            .to_string_lossy()
    );
    assert_eq!(device.pci.vendor_id, Some(0x1002));
    assert_eq!(device.pci.device_id, Some(0x74a0));
    assert_eq!(device.regions[0].size.bytes(), 8 << 30);
    let adapter = &device.adapter;
    assert_eq!(adapter.args["num_compute_units"], 4);
    assert_eq!(adapter.args["gem5_debug_flags"], json!([]));
    assert!(
        adapter
            .config
            .as_ref()
            .unwrap()
            .ends_with("devices/gpu/mi300x/gem5.yaml")
    );
}

#[test]
fn a_recipe_can_use_a_simulator_without_registering_its_name() {
    let (_directory, root) = tempdir();
    let library = root.join("resources");
    write(
        &library,
        "simulators/tt-fixture/recipe.toml",
        "schema = 1\n[source]\npath = 'third_party/tt-fixture'\n\
         [build]\nentry = 'build.py'\nconfig = 'Release'\nbinary = 'model'\n\
         [runtime]\n",
    );
    for name in ["build.py", "run.py"] {
        write(&library, &format!("simulators/tt-fixture/{name}"), "");
    }
    write(
        &library,
        "devices/test/fixture/device.toml",
        "schema = 1\n[pci]\nvendor_id = 1\ndevice_id = 2\n",
    );
    write(&library, "devices/test/fixture/model.json", "{}");
    write(
        &library,
        "devices/test/fixture/backend.yaml",
        r#"
version: 1
recipe:
  simulator: tt-fixture
  kind: fixture-model
  model: model.json
  ready_log: fixture-ready
  runtime:
    command: '{{ ["--config", model_file, "--socket", socket] | tojson }}'
  defaults: {memory_regions: []}
  requirements: {memory_map: false, regions: {}}
  parameters: {}
"#,
    );
    write(
        &library,
        "devices/test/second/device.toml",
        "schema = 1\n[pci]\nvendor_id = 1\ndevice_id = 3\n",
    );
    write(
        &library,
        "devices/test/second/model.json",
        "{\"different\":true}",
    );
    write(
        &library,
        "devices/test/second/backend.yaml",
        &fs::read_to_string(library.join("devices/test/fixture/backend.yaml")).unwrap(),
    );
    let source = document(
        &root,
        "machines:\n  - id: m\n    vhost: {use: base}\n    devices:\n      - {id: gpu, recipe: test/fixture/backend}\n      - {id: second, recipe: test/second/backend}\n",
    );
    let topology = load_with_workspace(&source, &library, &root).unwrap();
    let device = &topology.machines[0].devices[0];
    assert_eq!(
        serde_json::to_value(&device.model).unwrap(),
        json!("tt-fixture")
    );
    assert!(
        device
            .program
            .binary
            .ends_with("build/tt-fixture/x86_64/Release/model")
            || device
                .program
                .binary
                .ends_with("build/tt-fixture/aarch64/Release/model")
    );
    let second = &topology.machines[0].devices[1];
    assert_eq!(second.model, device.model);
    assert_eq!(second.program.binary, device.program.binary);
    assert_eq!(device.pci.device_id, Some(2));
    assert_eq!(second.pci.device_id, Some(3));
    let config = |device: &cosim_topology::Device| {
        serde_json::to_value(&device.adapter).unwrap()["config"].clone()
    };
    assert_ne!(config(device), config(second));
    let machine = &topology.machines[0];
    let paths = Paths::new();
    let memory = machine.memory_layout(page()).unwrap();
    for device in &machine.devices {
        let [socket, qmp, log, node] = paths.device(machine, device.id.as_str());
        let launch = device
            .launch(&DeviceContext {
                machine,
                layout: &memory,
                pool: &paths.pool,
                socket: &socket,
                qmp: &qmp,
                output_log: &log,
                node_dir: &node,
                run_dir: &paths.run,
            })
            .unwrap();
        assert_eq!(launch.argv[0], "--config");
        let selected = if device.pci.device_id == Some(2) {
            "fixture"
        } else {
            "second"
        };
        assert!(launch.argv[1].ends_with(&format!("devices/test/{selected}/model.json")));
    }
}

#[test]
fn device_recipe_rejects_invalid_parameters_identity_and_paths() {
    for (fields, expected) in [
        ("checks: {commands: []}", "checks cannot be replaced"),
        ("args: {num_compute_units: 0}", "num_compute_units"),
        ("args: {num_compute_units: 1025}", "num_compute_units"),
        ("args: {num_compute_units: true}", "num_compute_units"),
        ("args: {unknown: 1}", "unknown"),
        ("args: {extra: []}", "unknown recipe parameter extra"),
        (
            "args: {extra: ['--num-gpus=8', '--model-config=other.yaml', '--shared-pool=/other']}",
            "unknown recipe parameter extra",
        ),
        ("args: {gem5_debug_flags: [1]}", "gem5_debug_flags"),
        ("pci: {device_id: 1}", "device_id"),
        ("memory_regions: [{name: vram, size: 3G}]", "power of two"),
        ("memory_regions: [{name: other, size: 1G}]", "vram"),
        ("host_arch: invalid", "host_arch"),
        ("entry: other.py", "cannot be replaced"),
        ("config: other.yaml", "cannot be replaced"),
    ] {
        let (_directory, root) = tempdir();
        let source = document(
            &root,
            &format!(
                "machines:\n  - id: m\n    vhost: {{use: base, memory_map: '[]'}}\n    devices:\n      - recipe: gpu/mi300x/gem5\n        {fields}\n"
            ),
        );
        let error = failure(load_with_workspace(&source, &resources(), &root));
        assert!(error.contains(expected), "{fields}: {error}");
    }
    let (_directory, root) = tempdir();
    let source = document(
        &root,
        "machines:\n  - id: m\n    vhost: {use: base}\n    devices: [{recipe: gpu/mi300x/gem5}]\n",
    );
    assert!(
        failure(load_with_workspace(&source, &resources(), &root))
            .contains("requires vhost.memory_map")
    );
}

#[cfg(unix)]
#[test]
fn device_recipe_rejects_parent_traversal_and_escaping_recipe_files() {
    let (_directory, root) = tempdir();
    for identifier in ["../mi300x/gem5", "/gpu/mi300x/gem5", "gpu//mi300x/gem5"] {
        let source = document(
            &root,
            &format!(
                "machines:\n  - id: m\n    vhost: {{use: base, memory_map: '[]'}}\n    devices: [{{recipe: '{identifier}'}}]\n"
            ),
        );
        assert!(
            failure(load_with_workspace(&source, &resources(), &root))
                .contains("relative recipe path")
        );
    }
    let library = root.join("resources");
    for name in [
        "devices/gpu/mi300x/device.toml",
        "devices/gpu/mi300x/gem5.yaml",
        "devices/gpu/mi300x/gem5.py",
        "simulators/gem5/run.py",
        "simulators/gem5/build.py",
        "simulators/gem5/recipe.toml",
    ] {
        write(
            &library,
            name,
            &fs::read_to_string(resources().join(name)).unwrap(),
        );
    }
    let identity = library.join("devices/gpu/mi300x/device.toml");
    let outside = root.join("outside.toml");
    fs::rename(&identity, &outside).unwrap();
    #[cfg(unix)]
    std::os::unix::fs::symlink(&outside, &identity).unwrap();
    let source = document(
        &root,
        "machines:\n  - id: m\n    vhost: {use: base, memory_map: '[]'}\n    devices: [{recipe: gpu/mi300x/gem5}]\n",
    );
    assert!(failure(load_with_workspace(&source, &library, &root)).contains("escapes"));

    fs::remove_file(&identity).unwrap();
    fs::rename(&outside, &identity).unwrap();
    let config = library.join("simulators/gem5/run.py");
    let other = library.join("simulators/other/configs/model.py");
    fs::create_dir_all(other.parent().unwrap()).unwrap();
    fs::rename(&config, &other).unwrap();
    std::os::unix::fs::symlink(&other, &config).unwrap();
    assert!(failure(load_with_workspace(&source, &library, &root)).contains("escapes"));
    fs::remove_file(&config).unwrap();
    fs::rename(&other, &config).unwrap();
    let model = library.join("devices/gpu/mi300x/gem5.py");
    fs::rename(&model, &other).unwrap();
    std::os::unix::fs::symlink(&other, &model).unwrap();
    assert!(failure(load_with_workspace(&source, &library, &root)).contains("escapes"));
}

fn page() -> PageSize {
    PageSize::new(4096).unwrap()
}

/// Returns a temporary directory and its canonical path.
fn tempdir() -> (tempfile::TempDir, PathBuf) {
    let directory = tempfile::tempdir().unwrap();
    let path = fs::canonicalize(directory.path()).unwrap();
    (directory, path)
}

#[test]
fn workspace_paths_resolve_from_explicit_root_for_host_and_device_assets() {
    let (_directory, workspace) = tempdir();
    let resources = workspace.join("resources");
    let source = document(
        &resources,
        r#"
templates:
  workspace-device:
    kind: model
    ready_log: listening
    config: third_party/gem5/device.py
    runtime: {binary: third_party/gem5/bin/device}
    pci: {rom: third_party/gem5-resources/device.rom}
machines:
  - id: m
    vhost:
      use: base
      runtime: {binary: build/qemu/qemu-system-x86_64}
      kernel: third_party/gem5-resources/vmlinux
      initrd: third_party/gem5-resources/initrd
      disks:
        - {id: root, backing: third_party/gem5-resources/root.raw, format: raw}
    devices:
      - {use: workspace-device}
"#,
    );
    let topology = load_with_workspace(&source, &resources, &workspace).unwrap();
    let machine = &topology.machines[0];
    assert_eq!(
        machine.vhost.program.binary,
        workspace
            .join("build/qemu/qemu-system-x86_64")
            .to_string_lossy()
            .into_owned()
    );
    let boot = machine.vhost.boot.as_ref().unwrap();
    assert_eq!(
        boot.kernel,
        workspace.join("third_party/gem5-resources/vmlinux")
    );
    assert_eq!(
        boot.initrd,
        Some(workspace.join("third_party/gem5-resources/initrd"))
    );
    assert_eq!(
        machine.vhost.disks[0].source,
        workspace.join("third_party/gem5-resources/root.raw")
    );
    let device = &machine.devices[0];
    assert_eq!(
        device.program.binary,
        workspace
            .join("third_party/gem5/bin/device")
            .to_string_lossy()
            .into_owned()
    );
    let adapter = &device.adapter;
    assert_eq!(
        adapter.config.as_deref(),
        Some(workspace.join("third_party/gem5/device.py").as_path())
    );
    assert_eq!(
        device.pci.rom.as_deref(),
        Some(
            workspace
                .join("third_party/gem5-resources/device.rom")
                .as_path()
        )
    );
}

#[test]
fn workspace_paths_reject_parent_directory_traversal() {
    let (_directory, workspace) = tempdir();
    let resources = workspace.join("resources");
    let source = document(
        &resources,
        r#"
machines:
  - id: m
    vhost:
      use: base
      runtime: {binary: ../outside/qemu}
"#,
    );

    let error = load_with_workspace(&source, &resources, &workspace).unwrap_err();
    assert!(
        format!("{error:#}")
            .contains("workspace-relative paths must not contain parent-directory traversal")
    );
}

#[test]
fn workspace_paths_reject_environment_interpolation() {
    let (_directory, workspace) = tempdir();
    let resources = workspace.join("resources");
    let source = document(
        &resources,
        r#"
machines:
  - id: m
    vhost:
      use: base
      runtime: {binary: "${COSIM_WORKSPACE}/build/qemu/qemu-system-x86_64"}
"#,
    );

    let error = load_with_workspace(&source, &resources, &workspace).unwrap_err();
    assert!(format!("{error:#}").contains("without COSIM_WORKSPACE interpolation"));
}

#[test]
fn imports_templates_and_counts_expand_with_workspace_paths() {
    let (_directory, root) = tempdir();
    let root = root.as_path();
    write(
        root,
        "lib/devices/model.yaml",
        r#"
version: 1
templates:
  accel:
    kind: model
    ready_log: listening
    config: config/model.json
    runtime: {binary: bin/model, env: {MODE: base}}
    memory_regions: [{name: buffer, size: 4M}]
    pci: {rom: firmware/device.rom}
    args: {mode: fast, list: [1, 2]}
"#,
    );
    write(root, "lib/base.yaml", BASE);
    let source = write(
        root,
        "topology.yaml",
        r#"version: 1
imports: [lib/base.yaml, lib/devices/model.yaml]
templates:
  node:
    vhost:
      use: base
      kernel: images/vmlinux
      cmdline: console=ttyS0
      disks: [{id: root, backing: images/root.raw, format: raw}]
    devices:
      - {use: accel, count: 2, args: {list: [3]}, runtime: {env: {EXTRA: "1"}}}
      - {use: accel, id: solo, pci: {rom: images/override.rom}}
machines:
  - {id: n, use: node, count: 3}
"#,
    );
    let topology = load_with_workspace(&source, root, root).unwrap();
    let ids = topology
        .machines
        .iter()
        .map(|machine| machine.id.as_str())
        .collect::<Vec<_>>();
    assert_eq!(ids, ["n0", "n1", "n2"]);
    let machine = &topology.machines[1];
    let devices = machine
        .devices
        .iter()
        .map(|device| device.id.as_str())
        .collect::<Vec<_>>();
    assert_eq!(devices, ["accel-0", "accel-1", "solo"]);
    let device = &machine.devices[0];
    assert_eq!(
        device.program.binary,
        root.join("bin/model").to_str().unwrap()
    );
    assert_eq!(device.program.env["MODE"], "base");
    assert_eq!(device.program.env["EXTRA"], "1");
    let adapter = &device.adapter;
    assert_eq!(
        adapter.config.as_deref(),
        Some(root.join("config/model.json").as_path())
    );
    assert_eq!(adapter.args["list"], json!([3]));
    assert_eq!(adapter.args["mode"], "fast");
    assert_eq!(
        device.pci.rom.as_deref(),
        Some(root.join("firmware/device.rom").as_path())
    );
    assert_eq!(
        machine.devices[2].pci.rom.as_deref(),
        Some(root.join("images/override.rom").as_path())
    );
    assert_eq!(machine.vhost.program.binary, "qemu");
    let boot = machine.vhost.boot.as_ref().unwrap();
    assert_eq!(boot.kernel, root.join("images/vmlinux"));
    let disk = &machine.vhost.disks[0];
    assert_eq!(disk.source, root.join("images/root.raw"));
    assert_eq!(
        (disk.format, disk.mode),
        (DiskFormat::Raw, DiskMode::Overlay)
    );
}

#[test]
fn a_machine_can_replace_the_vhost_template_of_its_template() {
    let (_directory, root) = tempdir();
    write(
        &root,
        "lib/other.yaml",
        "version: 1\ntemplates:\n  other: {kind: vhost, runtime: {binary: other-qemu}, \
         memory: 128M, cpus: 2, accel: kvm, machine: virt}\n",
    );
    let source = write(
        &root,
        "topology.yaml",
        "version: 1\nimports: [lib/base.yaml, lib/other.yaml]\ntemplates:\n  \
         node: {vhost: {use: base, memory: 32M}}\nmachines:\n  \
         - {id: m, use: node, vhost: {use: other}}\n",
    );
    write(&root, "lib/base.yaml", BASE);
    let topology = cosim_topology::load(&source, &root).unwrap();
    let vhost = &topology.machines[0].vhost;
    assert_eq!(vhost.program.binary, "other-qemu");
    assert_eq!((vhost.machine.as_str(), vhost.cpus.get()), ("virt", 2));
    assert_eq!(vhost.memory.bytes(), 32 << 20);
}

#[test]
fn import_and_template_errors_name_their_cause() {
    let root = tempfile::tempdir().unwrap();
    let root = root.path();
    write(root, "a.yaml", "version: 1\nimports: [b.yaml]\n");
    write(root, "b.yaml", "version: 1\nimports: [a.yaml]\n");
    let cycle = failure(cosim_topology::load(&root.join("a.yaml"), root));
    assert!(cycle.contains("import cycle"), "{cycle}");

    write(
        root,
        "loop.yaml",
        "version: 1\ntemplates:\n  x: {use: y}\n  y: {use: x}\nmachines: [{id: m, use: x}]\n",
    );
    let template = failure(cosim_topology::load(&root.join("loop.yaml"), root));
    assert!(template.contains("template cycle"), "{template}");

    write(root, "one.yaml", "version: 1\ntemplates: {t: {}}\n");
    write(root, "two.yaml", "version: 1\ntemplates: {t: {}}\n");
    write(
        root,
        "both.yaml",
        "version: 1\nimports: [one.yaml, two.yaml]\n",
    );
    let duplicate = failure(cosim_topology::load(&root.join("both.yaml"), root));
    assert!(duplicate.contains("duplicate template t"), "{duplicate}");

    write(
        root,
        "dup-kind.yaml",
        "version: 1\nkinds:\n  k: {role: device, model: qemu, argv: [x]}\n",
    );
    write(
        root,
        "dup-kind-2.yaml",
        "version: 1\nimports: [dup-kind.yaml]\nkinds:\n  k: {role: device, model: qemu, argv: [y]}\n",
    );
    let duplicate_kind = failure(cosim_topology::load(&root.join("dup-kind-2.yaml"), root));
    assert!(
        duplicate_kind.contains("duplicate kind k"),
        "{duplicate_kind}"
    );

    write(root, "machines/m.yaml", "version: 1\n");
    write(
        root,
        "vhosts/h.yaml",
        "version: 1\nimports: [machines/m.yaml]\n",
    );
    let layering = failure(cosim_topology::load(&root.join("vhosts/h.yaml"), root));
    assert!(layering.contains("invalid import direction"), "{layering}");

    write(
        root,
        "shared/common.yaml",
        "version: 1\ntemplates: {common: {}}\n",
    );
    write(
        root,
        "shared/left.yaml",
        "version: 1\nimports: [common.yaml]\n",
    );
    write(
        root,
        "shared/right.yaml",
        "version: 1\nimports: [common.yaml]\n",
    );
    let diamond = write(
        root,
        "shared/top.yaml",
        "version: 1\nimports: [left.yaml, right.yaml, ../lib/base.yaml]\nmachines:\n  - {id: m, vhost: {use: base}}\n",
    );
    write(root, "lib/base.yaml", BASE);
    cosim_topology::load(&diamond, root).expect("a shared import is loaded once");
}

#[test]
fn validation_rejects_inconsistent_declarations() {
    let cases = [
        (", extra: 1", "[]", "unknown field `extra`"),
        (", boot: {kernel: image}", "[]", "unknown field `boot`"),
        (
            ", serial: {timeout: 5}",
            "[]",
            "serial.timeout requires serial.wait_for",
        ),
        (
            ", serial: {wait_for: up, timeout: 18446744073709551615}",
            "[]",
            "serial.timeout must be 1..86400 seconds",
        ),
        (", memory: 0", "[]", "byte size out of range"),
        (
            ", memory_align: 3M",
            "[]",
            "alignment must be a power of two",
        ),
        (
            "",
            "[{kind: model, runtime: {binary: m}}]",
            "device requires ready_log or qmp probe",
        ),
        (
            "",
            "[{kind: model, ready_log: up, runtime: {binary: m, argv: [a], command: '[]'}}]",
            "argv and command are mutually exclusive",
        ),
        (", runtime: {command: '{{'}", "[]", "command template"),
        (
            "",
            "[{kind: model, ready_log: up, runtime: {binary: m, argv: [a, '{% if %}']}}]",
            "argv[1] template",
        ),
        (
            "",
            "[{kind: model, qmp: true}]",
            "runtime.binary is required",
        ),
        (
            "",
            "[{id: Gpu, kind: model, ready_log: up, runtime: {binary: m}}, \
             {id: gpu, kind: model, ready_log: up, runtime: {binary: m}}]",
            "duplicate device gpu",
        ),
        (
            "",
            "[{kind: model, count: 5, ready_log: up, runtime: {binary: m}}]",
            "exceeds 4 devices allowed by vhost kind vhost",
        ),
        ("", "[{kind: missing}]", "unknown device kind missing"),
    ];
    for (vhost, devices, expected) in cases {
        let root = tempfile::tempdir().unwrap();
        let message = failure(machine(root.path(), vhost, devices));
        assert!(
            message.contains(expected),
            "vhost {vhost:?} devices {devices:?}: {message}"
        );
    }
}

#[test]
fn vhost_validation_rejects_inconsistent_declarations() {
    let cases = [
        (
            "disks: [{id: d, path: a, backing: b}]",
            "exactly one of path or backing",
        ),
        (
            "disks: [{id: d, path: a, shared: true}]",
            "shared disks must be readonly",
        ),
        (
            "disks: [{id: d, path: a, readonly: false}]",
            "direct writes require readonly: false and shared: false",
        ),
        (
            "disks: [{id: d, path: a, create: true}]",
            "create: true requires size",
        ),
        (
            "disks: [{id: d, path: a, size: 1M}]",
            "size requires create: true",
        ),
        (
            "disks: [{id: d, path: a, format: vmdk}]",
            "unknown variant `vmdk`",
        ),
        ("cmdline: quiet", "require vhost.kernel or vhost.image"),
    ];
    for (fields, expected) in cases {
        let root = tempfile::tempdir().unwrap();
        let error = failure(machine(root.path(), &format!(", {fields}"), "[]"));
        assert!(error.contains(expected), "vhost {fields:?}: {error}");
    }
}

#[test]
fn guest_hints_require_a_vhost_kernel_or_image() {
    let root = tempfile::tempdir().unwrap();
    let error = failure(machine(
        root.path(),
        "",
        "[{kind: model, ready_log: up, runtime: {binary: m}, guest_hints: {cmdline: quiet}}]",
    ));
    assert!(error.contains("guest_hints.cmdline requires vhost.image or vhost.kernel"));
}

#[test]
fn image_recipe_materializes_a_kernel_and_immutable_root_disk() {
    let root = tempfile::tempdir().unwrap();
    let mut topology = machine(
        root.path(),
        ", image: ubuntu/24.04/x86_64/rocm/7.0, cmdline: console=ttyS0 root=/dev/vda1 rw",
        "[]",
    )
    .unwrap();
    let kernel = root
        .path()
        .join("build/images/ubuntu/24.04/x86_64/rocm/7.0/kernel");
    let disk = root
        .path()
        .join("build/images/ubuntu/24.04/x86_64/rocm/7.0/disk");
    let vhost = &mut topology.machines[0].vhost;
    cosim_topology::materialize_image_recipe(
        vhost,
        Some(kernel.clone()),
        disk.clone(),
        DiskFormat::Qcow2,
    )
    .unwrap();
    assert_eq!(vhost.boot.as_ref().unwrap().kernel, kernel);
    assert_eq!(
        vhost.boot.as_ref().unwrap().cmdline.as_deref(),
        Some("console=ttyS0 root=/dev/vda1 rw")
    );
    assert_eq!(vhost.disks.len(), 1);
    assert_eq!(vhost.disks[0].id.as_str(), "root");
    assert_eq!(vhost.disks[0].source, disk);
    assert_eq!(vhost.disks[0].mode, DiskMode::Overlay);
    assert!(vhost.disks[0].boot);
}

#[test]
fn vhost_image_is_a_recipe_path_not_an_object() {
    let root = tempfile::tempdir().unwrap();
    let error = failure(machine(
        root.path(),
        ", image: {recipe: ubuntu/24.04/x86_64/rocm/7.0}",
        "[]",
    ));
    assert!(error.contains("invalid type"), "{error}");
}

#[test]
fn image_recipe_rejects_disk_ids_that_differ_only_by_ascii_case() {
    let root = tempfile::tempdir().unwrap();
    let mut topology = machine(
        root.path(),
        ", image: ubuntu/24.04/x86_64/rocm/7.0, disks: [{id: ROOT, path: existing.qcow2}]",
        "[]",
    )
    .unwrap();
    let error = cosim_topology::materialize_image_recipe(
        &mut topology.machines[0].vhost,
        None,
        root.path()
            .join("build/images/ubuntu/24.04/x86_64/rocm/7.0/disk"),
        DiskFormat::Qcow2,
    )
    .unwrap_err()
    .to_string();

    assert!(error.contains("conflicts with vhost disk root"), "{error}");
}

#[test]
fn disk_modes_follow_access_and_snapshot_declarations() {
    let root = tempfile::tempdir().unwrap();
    let topology = machine(
        root.path(),
        ", snapshot: false, disks: [{id: base, backing: a}, {id: plain, path: b}, {id: ro, path: c, readonly: true}, {id: rw, path: d, readonly: false, shared: false}, {id: new, path: e, create: true, size: 1M, readonly: false, shared: false}]",
        "[]",
    )
    .unwrap();
    let modes = topology.machines[0]
        .vhost
        .disks
        .iter()
        .map(|disk| (disk.id.as_str(), disk.mode))
        .collect::<Vec<_>>();
    assert_eq!(
        modes,
        [
            ("base", DiskMode::Overlay),
            ("plain", DiskMode::Overlay),
            ("ro", DiskMode::ReadOnly),
            ("rw", DiskMode::Direct),
            ("new", DiskMode::Direct),
        ]
    );
    let root = tempfile::tempdir().unwrap();
    let topology = machine(
        root.path(),
        ", snapshot: true, disks: [{id: rw, path: d, readonly: false, shared: false}]",
        "[]",
    )
    .unwrap();
    assert_eq!(topology.machines[0].vhost.disks[0].mode, DiskMode::Overlay);
}

#[test]
fn shared_images_reject_direct_writers_and_conflicting_creation() {
    let root = tempfile::tempdir().unwrap();
    let direct = document(
        root.path(),
        "machines:\n  - id: m\n    count: 2\n    vhost: {use: base, disks: [{id: d, path: /images/a, readonly: false, shared: false}]}\n",
    );
    let message = failure(cosim_topology::load(&direct, root.path()));
    assert!(message.contains("written directly"), "{message}");
    let readers = document(
        root.path(),
        "machines:\n  - id: m\n    count: 2\n    vhost: {use: base, disks: [{id: d, path: /images/a, readonly: true}]}\n",
    );
    cosim_topology::load(&readers, root.path()).expect("readers may share an image");
    let creators = document(
        root.path(),
        "machines:\n  - id: a\n    vhost: {use: base, disks: [{id: d1, path: /images/n, create: true, size: 1M, readonly: true}]}\n  - id: b\n    vhost: {use: base, disks: [{id: d2, path: /images/n, create: true, size: 2M, readonly: true}]}\n",
    );
    let message = failure(cosim_topology::load(&creators, root.path()));
    assert!(message.contains("conflicting creation"), "{message}");
}

#[test]
fn memory_layout_aligns_regions_to_page_and_declared_alignment() {
    let root = tempfile::tempdir().unwrap();
    let topology = machine(
        root.path(),
        ", memory: 3M, memory_align: 2M",
        "[{id: a, kind: model, ready_log: up, runtime: {binary: m}, memory_regions: \
         [{name: buffer, size: 4096, align: 1G}, {name: tail, size: 8K, align: 4096}]}]",
    )
    .unwrap();
    let machine = &topology.machines[0];
    let layout = machine.memory_layout(page()).unwrap();
    assert_eq!((layout.ram.offset, layout.ram.size), (0, 3 << 20));
    let regions = layout.regions_of(&machine.devices[0].id);
    assert_eq!((regions[0].offset, regions[0].size), (1 << 30, 4096));
    assert_eq!(regions[1].offset, (1 << 30) + 4096);
    assert_eq!(layout.size, (1 << 30) + 4096 + 8192);

    let large_page = PageSize::new(65536).unwrap();
    let message = failure(machine.memory_layout(large_page));
    assert!(
        message.contains("multiple of the 65536-byte page size"),
        "{message}"
    );
    assert!(PageSize::new(4097).is_err());

    let root = tempfile::tempdir().unwrap();
    let topology = machine_overflow(root.path());
    let message = failure(topology.machines[0].memory_layout(page()));
    assert!(
        message.contains("overflow") || message.contains("maximum file size"),
        "{message}"
    );
}

fn machine_overflow(root: &Path) -> Topology {
    machine(
        root,
        ", memory: 4611686018427387904",
        "[{id: a, kind: model, ready_log: up, runtime: {binary: m}, memory_regions: \
         [{name: buffer, size: 4611686018427387904, align: 4611686018427387904}]}]",
    )
    .unwrap()
}

#[test]
fn guest_memory_maps_split_platform_holes_and_reject_invalid_ranges() {
    let topology =
        cosim_topology::load(&resources().join("machines/gpu-8.yaml"), &resources()).unwrap();
    let layout = topology.machines[0].memory_layout(page()).unwrap();
    let ranges = layout
        .guest_ranges
        .iter()
        .map(|range| (range.start, range.size, range.offset))
        .collect::<Vec<_>>();
    assert_eq!(ranges, [(0, 2 << 30, 0), (4 << 30, 30 << 30, 2 << 30)]);
    let topology = cosim_topology::load(
        &resources().join("machines/gem5-aarch64.yaml"),
        &resources(),
    )
    .unwrap();
    let layout = topology.machines[0].memory_layout(page()).unwrap();
    assert_eq!(layout.guest_ranges[0].start, 1 << 30);

    for (map, expected) in [
        (
            r#"'[{"start": 0, "size": "32M"}, {"start": 16777216, "size": "32M"}]'"#,
            "overlap",
        ),
        (
            r#"'[{"start": 0, "size": "32M"}]'"#,
            "cover exactly vhost.memory",
        ),
        (r#"'[{"start": 1, "size": "64M"}]'"#, "page size"),
        ("'{{ missing }}'", "render vhost.memory_map"),
    ] {
        let root = tempfile::tempdir().unwrap();
        let topology = machine(root.path(), &format!(", memory_map: {map}"), "[]").unwrap();
        let message = failure(topology.machines[0].memory_layout(page()));
        assert!(message.contains(expected), "{map}: {message}");
    }
}

/// Session paths for a machine, as a planner would assign them.
struct Paths {
    pool: PathBuf,
    run: PathBuf,
}

impl Paths {
    fn new() -> Self {
        Self {
            pool: PathBuf::from("/pool,dir/m0/pool"),
            run: PathBuf::from("/run,dir"),
        }
    }

    fn device(&self, machine: &Machine, id: &str) -> [PathBuf; 4] {
        let base = self.run.join(machine.id.as_str());
        [
            base.join(format!("{id}.sock")),
            base.join(format!("{id}.qmp.sock")),
            base.join(id).join("output.log"),
            base.join(id),
        ]
    }
}

#[test]
fn gem5_adapter_renders_command_and_readiness() {
    let topology = cosim_topology::load(
        &resources().join("machines/mixed-models.yaml"),
        &resources(),
    )
    .unwrap();
    let machine = &topology.machines[0];
    let layout = machine.memory_layout(page()).unwrap();
    let paths = Paths::new();

    let gem5 = &machine.devices[1];
    let [socket, qmp, log, node] = paths.device(machine, gem5.id.as_str());
    let context = DeviceContext {
        machine,
        layout: &layout,
        pool: &paths.pool,
        socket: &socket,
        qmp: &qmp,
        output_log: &log,
        node_dir: &node,
        run_dir: &paths.run,
    };
    let launch = gem5.launch(&context).unwrap();
    let vram = &layout.regions_of(&gem5.id)[0];
    assert_eq!(vram.offset, (8 << 30) + (16 << 30));
    for expected in [
        format!("--pool-vram-offset={}", vram.offset),
        format!("--dgpu-mem-size={}B", 16u64 << 30),
        format!("--shared-pool={}", paths.pool.display()),
        "--num-compute-units=40".to_owned(),
    ] {
        assert!(
            launch.argv.contains(&expected),
            "missing {expected}: {:?}",
            launch.argv
        );
    }
    let ranges = launch
        .argv
        .iter()
        .find_map(|arg| arg.strip_prefix("--host-memory-ranges="))
        .unwrap();
    assert_eq!(
        serde_json::from_str::<serde_json::Value>(ranges).unwrap(),
        serde_json::to_value(&layout.guest_ranges).unwrap()
    );
    let config = launch
        .argv
        .iter()
        .position(|arg| arg.ends_with("simulators/gem5/run.py"))
        .unwrap();
    assert_eq!(launch.argv[config + 1], "--model-config");
    assert!(launch.argv[config + 2].ends_with("devices/gpu/mi300x/gem5.yaml"));
    let listener = launch
        .argv
        .iter()
        .position(|arg| arg == "--listener-mode=off")
        .unwrap();
    assert!(
        listener < config,
        "gem5 options precede the configuration script"
    );
    assert_eq!(
        launch.probes,
        [
            Probe::Log {
                path: log.clone(),
                marker: format!(
                    "MI300XVfioUser: listening on {} (vfio-user protocol)",
                    socket.display()
                ),
                timeout: None,
            },
            Probe::Socket {
                path: socket.clone()
            },
        ]
    );
}

#[test]
fn qemu_adapter_renders_command_and_readiness() {
    let topology = cosim_topology::load(
        &resources().join("machines/mixed-models.yaml"),
        &resources(),
    )
    .unwrap();
    let machine = &topology.machines[0];
    let layout = machine.memory_layout(page()).unwrap();
    let paths = Paths::new();
    let edu = &machine.devices[2];
    let [socket, qmp, log, node] = paths.device(machine, edu.id.as_str());
    let context = DeviceContext {
        machine,
        layout: &layout,
        pool: &paths.pool,
        socket: &socket,
        qmp: &qmp,
        output_log: &log,
        node_dir: &node,
        run_dir: &paths.run,
    };
    let launch = edu.launch(&context).unwrap();
    let qmp_text = format!(
        "unix:{},server=on,wait=off",
        qmp.display().to_string().replace(',', ",,")
    );
    assert!(launch.argv.contains(&qmp_text), "{:?}", launch.argv);
    let server: serde_json::Value = serde_json::from_str(launch.argv.last().unwrap()).unwrap();
    assert_eq!(server["device"], "device0");
    assert_eq!(server["socket"]["path"], json!(socket));
    assert_eq!(
        launch.probes,
        [Probe::Socket { path: socket }, Probe::Qmp { path: qmp }]
    );
}

#[test]
fn rocjitsu_recipe_resolves_its_runtime_and_identity() {
    let (_directory, root) = tempdir();
    let source = document(
        &root,
        r#"
machines:
  - id: m0
    vhost: {use: base}
    devices:
      - {id: gpu, recipe: gpu/mi455x/rocjitsu, host_arch: x86_64}
"#,
    );
    let topology = load_with_workspace(&source, &resources(), &root).unwrap();
    let machine = &topology.machines[0];
    let device = &machine.devices[0];
    assert_eq!(device.model.as_str(), "rocjitsu");
    assert_eq!(device.pci.device_id, Some(0x75c1));
    assert!(device.regions.is_empty());
    assert_eq!(device.program.binary, "python3");

    assert!(
        serde_json::to_value(&device.adapter).unwrap()["config"]
            .as_str()
            .unwrap()
            .ends_with("devices/gpu/mi455x/rocjitsu.yaml")
    );
}

#[test]
fn rocjitsu_adapter_renders_command_and_readiness() {
    let topology = cosim_topology::load(
        &resources().join("machines/ubuntu-mi455x.yaml"),
        &resources(),
    )
    .unwrap();
    let machine = &topology.machines[0];
    let device = &machine.devices[0];
    let paths = Paths::new();
    let [socket, qmp, log, node] = paths.device(machine, device.id.as_str());
    let layout = machine.memory_layout(page()).unwrap();
    let launch = device
        .launch(&DeviceContext {
            machine,
            layout: &layout,
            pool: &paths.pool,
            socket: &socket,
            qmp: &qmp,
            output_log: &log,
            node_dir: &node,
            run_dir: &paths.run,
        })
        .unwrap();
    assert!(launch.argv[0].ends_with("resources/simulators/rocjitsu/run.py"));
    assert_eq!(launch.argv[1], "--model-config");
    assert!(launch.argv[2].ends_with("resources/devices/gpu/mi455x/rocjitsu.yaml"));
    assert_eq!(
        launch.argv[3..],
        [
            "--output-config",
            node.join("model.json").to_str().unwrap(),
            "--vfio-socket",
            socket.to_str().unwrap()
        ]
    );
    assert_eq!(
        launch.probes,
        [
            Probe::Log {
                path: log,
                marker: format!("vfu: serving AMD Instinct MI455X on {}", socket.display()),
                timeout: None,
            },
            Probe::Socket { path: socket },
        ],
    );
}

#[test]
fn template_devices_receive_region_offsets_and_configuration() {
    let (_directory, root) = tempdir();
    let topology = machine(
        &root,
        "",
        "[{id: a, kind: model, ready_log: up, config: model.json, args: {mode: fast}, \
         runtime: {binary: m}, memory_regions: [{name: buffer, size: 8K, align: 4096}]}]",
    )
    .unwrap();
    let machine = &topology.machines[0];
    let layout = machine.memory_layout(page()).unwrap();
    let paths = Paths::new();
    let [socket, qmp, log, node] = paths.device(machine, "a");
    let launch = machine.devices[0]
        .launch(&DeviceContext {
            machine,
            layout: &layout,
            pool: &paths.pool,
            socket: &socket,
            qmp: &qmp,
            output_log: &log,
            node_dir: &node,
            run_dir: &paths.run,
        })
        .unwrap();
    assert_eq!(
        launch.argv,
        [
            root.join("model.json").to_str().unwrap(),
            socket.to_str().unwrap(),
            &(64u64 << 20).to_string(),
            "fast",
        ]
    );
}

#[test]
fn resource_vhost_template_attaches_devices_behind_root_ports() {
    let resource_root = resources();
    let workspace = fs::canonicalize(resource_root.parent().unwrap()).unwrap();
    let mut topology = cosim_topology::load(
        &resource_root.join("machines/mixed-models.yaml"),
        &resource_root,
    )
    .unwrap();
    let image_dir = workspace.join("build/images/ubuntu/24.04/x86_64/rocm/7.0");
    cosim_topology::materialize_image_recipe(
        &mut topology.machines[0].vhost,
        Some(image_dir.join("kernel")),
        image_dir.join("disk"),
        DiskFormat::Qcow2,
    )
    .unwrap();
    let machine = &topology.machines[0];
    let layout = machine.memory_layout(page()).unwrap();
    let paths = Paths::new();
    let sockets = machine
        .devices
        .iter()
        .map(|device| paths.device(machine, device.id.as_str())[0].clone())
        .collect::<Vec<_>>();
    let vhost_dir = paths.run.join("m0/vhost");
    let overlay = paths.run.join("m0/root.qcow2");
    let disk = &machine.vhost.disks[0];
    let launch = machine
        .vhost
        .launch(&VhostContext {
            machine,
            layout: &layout,
            pool: &paths.pool,
            qmp: &paths.run.join("m0/qmp.sock"),
            serial: &paths.run.join("m0/serial.sock"),
            serial_log: &vhost_dir.join("serial.log"),
            node_dir: &vhost_dir,
            run_dir: &paths.run,
            boot: machine.vhost.boot.as_ref(),
            disks: vec![VhostDisk {
                disk,
                path: &overlay,
                format: DiskFormat::Qcow2,
                readonly: false,
            }],
            devices: machine
                .devices
                .iter()
                .zip(&sockets)
                .map(|(device, socket)| VhostDevice { device, socket })
                .collect(),
        })
        .unwrap();
    let devices = launch
        .argv
        .windows(2)
        .filter(|pair| pair[0] == "-device")
        .map(|pair| serde_json::from_str::<serde_json::Value>(&pair[1]).unwrap())
        .collect::<Vec<_>>();
    let ports = devices
        .iter()
        .filter(|device| device["driver"] == "pcie-root-port")
        .map(|device| (device["addr"].clone(), device["multifunction"].clone()))
        .collect::<Vec<_>>();
    assert_eq!(
        ports,
        [
            (json!("10.0"), json!(true)),
            (json!("10.1"), json!(false)),
            (json!("10.2"), json!(false)),
            (json!("10.3"), json!(false)),
        ]
    );
    let clients = devices
        .iter()
        .filter(|device| device["driver"] == "vfio-user-pci")
        .map(|device| (device["bus"].clone(), device["socket"]["path"].clone()))
        .collect::<Vec<_>>();
    assert_eq!(clients[3], (json!("rp3"), json!(sockets[3])));
    let kernel = launch.argv.iter().position(|arg| arg == "-kernel").unwrap();
    assert!(launch.argv[kernel + 1].ends_with("build/images/ubuntu/24.04/x86_64/rocm/7.0/kernel"));
    let append = launch.argv.iter().position(|arg| arg == "-append").unwrap();
    assert!(launch.argv[append + 1].starts_with("console=ttyS0"));
    let blockdev = launch
        .argv
        .iter()
        .position(|arg| arg == "-blockdev")
        .unwrap();
    let file: serde_json::Value = serde_json::from_str(&launch.argv[blockdev + 1]).unwrap();
    assert_eq!(file["filename"], json!(overlay));
}

#[test]
fn repository_resources_render_every_process() {
    for directory in ["machines", "clusters"] {
        for entry in fs::read_dir(resources().join(directory)).unwrap() {
            let path = entry.unwrap().path();
            let topology = cosim_topology::load(&path, &resources())
                .unwrap_or_else(|error| panic!("{}: {error:#}", path.display()));
            for machine in &topology.machines {
                let layout = machine.memory_layout(page()).unwrap();
                let paths = Paths::new();
                let mut sockets = Vec::new();
                for device in &machine.devices {
                    let [socket, qmp, log, node] = paths.device(machine, device.id.as_str());
                    device
                        .launch(&DeviceContext {
                            machine,
                            layout: &layout,
                            pool: &paths.pool,
                            socket: &socket,
                            qmp: &qmp,
                            output_log: &log,
                            node_dir: &node,
                            run_dir: &paths.run,
                        })
                        .unwrap_or_else(|error| panic!("{}: {error:#}", path.display()));
                    sockets.push(socket);
                }
                let vhost_dir = paths.run.join("vhost");
                machine
                    .vhost
                    .launch(&VhostContext {
                        machine,
                        layout: &layout,
                        pool: &paths.pool,
                        qmp: &paths.run.join("qmp.sock"),
                        serial: &paths.run.join("serial.sock"),
                        serial_log: &vhost_dir.join("serial.log"),
                        node_dir: &vhost_dir,
                        run_dir: &paths.run,
                        boot: None,
                        disks: Vec::new(),
                        devices: machine
                            .devices
                            .iter()
                            .zip(&sockets)
                            .map(|(device, socket)| VhostDevice { device, socket })
                            .collect(),
                    })
                    .unwrap_or_else(|error| panic!("{}: {error:#}", path.display()));
            }
        }
    }
    let schema = serde_json::to_value(cosim_topology::schema()).unwrap();
    assert!(schema["properties"]["machines"].is_object());
}

#[test]
fn riscv_vhost_maps_shared_ram_at_the_virt_dram_base() {
    let root = resources();
    let topology = cosim_topology::load(&root.join("machines/openruyi-gpu.yaml"), &root).unwrap();
    let machine = &topology.machines[0];
    assert_eq!(machine.vhost.machine, "virt,aia=aplic-imsic");
    assert_eq!(machine.vhost.accel, "tcg");
    assert_eq!(machine.vhost.cpu.as_deref(), Some("rva23s64,sv48=on"));
    let layout = machine.memory_layout(page()).unwrap();
    let ranges = serde_json::to_value(&layout.guest_ranges).unwrap();
    assert_eq!(ranges[0]["start"], json!(0x8000_0000u64));
    assert_eq!(ranges[0]["size"], json!(4u64 << 30));
    assert_eq!(layout.ram.offset, 0);
    assert_eq!(
        layout.regions_of(&machine.devices[0].id)[0].offset,
        4u64 << 30
    );
}

#[test]
fn overlays_patch_machines_and_devices_without_modifying_base() {
    let (_directory, root) = tempdir();
    let overlay = write(
        &root,
        "ci-overlay.yaml",
        r#"
version: 1
machines:
  - id: m0
    vhost: {memory: 4G, cpus: 2}
    devices:
      - use: mi300x
        memory_regions: [{name: vram, size: 4G, align: 2M}]
"#,
    );
    let topology = cosim_topology::load_with_overlays(
        &resources().join("machines/single-gpu.yaml"),
        &[overlay],
        &resources(),
        &root,
    )
    .unwrap();
    let machine = &topology.machines[0];
    assert_eq!(machine.vhost.memory.bytes(), 4 << 30);
    assert_eq!(machine.vhost.cpus.get(), 2);
    assert_eq!(machine.devices[0].regions[0].size.bytes(), 4 << 30);
    assert_eq!(machine.devices[0].compute.isa.as_deref(), Some("gfx942"));

    let replace = write(
        &root,
        "replace-device.yaml",
        r#"
version: 1
imports: [devices/pci/qemu-edu.yaml]
machines:
  - id: m0
    devices:
      - {id: edu0, use: qemu-edu}
"#,
    );
    let replaced = cosim_topology::load_with_overlays(
        &resources().join("machines/single-gpu.yaml"),
        &[replace],
        &resources(),
        &root,
    )
    .unwrap();
    assert_eq!(replaced.machines[0].devices.len(), 1);
    assert_eq!(replaced.machines[0].devices[0].id.as_str(), "edu0");
    assert_eq!(replaced.machines[0].devices[0].model.as_str(), "qemu");

    let bad = write(
        &root,
        "bad-overlay.yaml",
        "version: 1\nmachines:\n  - id: missing\n    vhost: {cpus: 1}\n",
    );
    let error = failure(cosim_topology::load_with_overlays(
        &resources().join("machines/single-gpu.yaml"),
        &[bad],
        &resources(),
        &root,
    ));
    assert!(error.contains("unknown machine missing"), "{error}");
}
