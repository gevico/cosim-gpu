// SPDX-License-Identifier: Apache-2.0

//! Loads YAML topology descriptions into validated values.
//!
//! The crate reads only topology documents. Values that depend on the
//! executing system, such as page size, `PATH` and session paths, are
//! supplied by callers through [`PageSize`], [`DeviceContext`] and
//! [`VhostContext`].

mod adapter;
mod graph;
mod layout;
mod loader;
mod model;
mod raw;
mod recipe;
mod resolve;
mod size;

pub use adapter::{
    CommandTemplate, DeviceContext, Launch, Probe, TemplateDevice, VhostContext, VhostDevice,
    VhostDisk,
};
pub use graph::graph;
pub use layout::{DeviceRegions, GuestRange, MemoryLayout, PageSize, Region};
pub use loader::{load, load_overlays, load_with_overlays, load_with_workspace, workspace_root};
pub use model::{
    Compute, Device, DeviceGuest, DeviceModel, DirectBoot, Disk, DiskBus, DiskFormat, DiskMode,
    GuestHints, Identifier, ImageRecipe, Machine, MemoryRegion, ModelChecks, Pci, Program, Role,
    SerialReady, ShutdownMode, Topology, Vhost,
};
pub use recipe::{ImageSpec, load_image_recipe};
pub use size::ByteSize;

/// Adds the verified kernel and root disk selected by one vHost image recipe.
pub fn materialize_image_recipe(
    vhost: &mut Vhost,
    kernel: Option<std::path::PathBuf>,
    disk: std::path::PathBuf,
    disk_format: DiskFormat,
) -> anyhow::Result<()> {
    resolve::materialize_image_recipe(vhost, kernel, disk, disk_format)
}

/// Generates the JSON Schema of topology documents.
pub fn schema() -> schemars::Schema {
    schemars::schema_for!(raw::Document)
}
