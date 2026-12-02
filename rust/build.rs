use std::{env, path::PathBuf, process::Command};

fn main() {
    for path in ["scripts/build_font.py", "src/en.json", "rust"] {
        println!("cargo:rerun-if-changed={path}");
    }
    println!("cargo:rerun-if-env-changed=KIMIRC_BUILD_FONT");
    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap()).join("ui-font.bin");
    let status = Command::new("python3")
        .arg("scripts/build_font.py")
        .arg(out)
        .status()
        .expect("构建字模需要 python3、Pillow 和 fonts-noto-cjk");
    assert!(status.success(), "生成界面字模失败");
}
