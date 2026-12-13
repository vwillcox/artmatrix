export TERM=${TERM:="xterm-256color"}

# cache buster: 2026-11-11

MICROPYTHON_FLAVOUR="pimoroni"
MICROPYTHON_VERSION="f5a71a6f4b3e3b3527dafd31c2c1654b95e6f0f4"

PIMORONI_PICO_FLAVOUR="pimoroni"
PIMORONI_PICO_VERSION="ca1224245767da8ca12bf9c2500d9a8e452d9bc8"

PIMORONI_PICOVECTOR_VERSION="01e0b85c7539b6f43310cdaabb288e2fad1198be"

# plugins put in the filesystem image and switched on in defaults/config.py.
# board/manifest.txt names each folder too
ARTMATRIX_PLUGINS_VERSION="main"
BUNDLED_PLUGINS=(aurora domain_warp flow resonance)

PY_DECL_VERSION="v0.0.5"
DIR2UF2_VERSION="v0.1.0"


function log_success {
	echo -e "$(tput setaf 2)$1$(tput sgr0)"
}

function log_inform {
	echo -e "$(tput setaf 6)$1$(tput sgr0)"
}

function log_warning {
	echo -e "$(tput setaf 1)$1$(tput sgr0)"
}

function ci_pimoroni_pico_clone {
    log_inform "Using Pimoroni Pico $PIMORONI_PICO_FLAVOUR/$PIMORONI_PICO_VERSION"
    git clone https://github.com/$PIMORONI_PICO_FLAVOUR/pimoroni-pico "$CI_BUILD_ROOT/pimoroni-pico"
    git -C "$CI_BUILD_ROOT/pimoroni-pico" checkout $PIMORONI_PICO_VERSION
    git -C "$CI_BUILD_ROOT/pimoroni-pico" submodule update --init
}

function ci_pimoroni_picovector_clone {
    log_inform "Using Pimoroni PicoVector pimoroni/$PIMORONI_PICOVECTOR_VERSION"
    git clone https://github.com/pimoroni/picovector-micropython "$CI_BUILD_ROOT/picovector-micropython"
    git -C "$CI_BUILD_ROOT/picovector-micropython" checkout $PIMORONI_PICOVECTOR_VERSION
    git -C "$CI_BUILD_ROOT/picovector-micropython" submodule update --init
}

function ci_plugins_clone {
    log_inform "Using Art Matrix plugins pimoroni/$ARTMATRIX_PLUGINS_VERSION"
    git clone https://github.com/pimoroni/artmatrix-plugins "$CI_BUILD_ROOT/artmatrix-plugins"
    git -C "$CI_BUILD_ROOT/artmatrix-plugins" checkout $ARTMATRIX_PLUGINS_VERSION
}

function ci_apply_patch {
    TREE=$1
    PATCH="$CI_PROJECT_ROOT/ci/$2"
    if ! git -C "$TREE" apply "$PATCH"; then
        log_warning "Failed to apply $2 to $TREE"
        return 1
    fi
    log_inform "Applied $2"
}

function ci_micropython_clone {
    log_inform "Using MicroPython $MICROPYTHON_FLAVOUR/$MICROPYTHON_VERSION"
    git clone https://github.com/$MICROPYTHON_FLAVOUR/micropython "$CI_BUILD_ROOT/micropython"
    git -C "$CI_BUILD_ROOT/micropython" checkout $MICROPYTHON_VERSION
    git -C "$CI_BUILD_ROOT/micropython" submodule update --init lib/pico-sdk
    git -C "$CI_BUILD_ROOT/micropython" submodule update --init lib/cyw43-driver
    git -C "$CI_BUILD_ROOT/micropython" submodule update --init lib/lwip
    git -C "$CI_BUILD_ROOT/micropython" submodule update --init lib/mbedtls
    git -C "$CI_BUILD_ROOT/micropython" submodule update --init lib/micropython-lib
    git -C "$CI_BUILD_ROOT/micropython" submodule update --init lib/tinyusb
    git -C "$CI_BUILD_ROOT/micropython" submodule update --init lib/btstack

    # A patch that stops applying after a version bump must fail the build, not be silently
    # skipped. Dropping the basepri patch is how ArtMatrix lost display-during-flash.
    ci_apply_patch "$CI_BUILD_ROOT/micropython" micropython-rp2-flash-basepri.patch || return $?
    ci_apply_patch "$CI_BUILD_ROOT/micropython/lib/pico-sdk" pico-sdk-crt0-startup-rosc.patch || return $?
    ci_apply_patch "$CI_BUILD_ROOT/micropython/lib/pico-sdk" pico-sdk-multicore-lockout-basepri.patch || return $?
    ci_apply_patch "$CI_BUILD_ROOT/micropython/lib/cyw43-driver" cyw43-driver-bounded-auth-retry.patch || return $?
}

function ci_tools_clone {
    mkdir -p "$CI_BUILD_ROOT/tools"
    git clone https://github.com/gadgetoid/py_decl -b "$PY_DECL_VERSION" "$CI_BUILD_ROOT/tools/py_decl"
    git clone https://github.com/gadgetoid/dir2uf2 -b "$DIR2UF2_VERSION" "$CI_BUILD_ROOT/tools/dir2uf2"
}

function ci_micropython_build_mpy_cross {
    ccache --zero-stats || true
    CROSS_COMPILE="ccache " make -C "$CI_BUILD_ROOT/micropython/mpy-cross"
    ccache --show-stats || true
}

function ci_apt_install_build_deps {
    sudo apt update && sudo apt install ccache
}

function ci_install_build_deps {
    ci_apt_install_build_deps
}

function ci_python_prepare {
    python3 -m pip install -r "${CI_BUILD_ROOT}/micropython/tools/mpremote/requirements.txt"
    python3 -m pip install -r "${CI_PROJECT_ROOT}/ci/requirements.txt"
}

function ci_prepare_all {
    ci_tools_clone || return $?
    ci_micropython_clone || return $?
    ci_pimoroni_pico_clone || return $?
    ci_pimoroni_picovector_clone || return $?
    ci_plugins_clone || return $?
    ci_micropython_build_mpy_cross || return $?
}

function ci_debug {
    log_inform "Project root: $CI_PROJECT_ROOT"
    log_inform "Build root: $CI_BUILD_ROOT"
}

function micropython_version {
    BOARD=$1
    echo "MICROPY_GIT_TAG=$MICROPYTHON_VERSION, $BOARD $TAG_OR_SHA" >> $GITHUB_ENV
    echo "MICROPY_GIT_HASH=$MICROPYTHON_VERSION-$TAG_OR_SHA" >> $GITHUB_ENV
}

function ci_genversion {
    MICROPYTHON_SHA=`git -C "$CI_BUILD_ROOT/micropython" describe --always --long --abbrev=40 HEAD`
    PIMORONI_PICO_SHA=`git -C "$CI_BUILD_ROOT/pimoroni-pico" describe --always --long --abbrev=40 HEAD`

    # releases show their tag on the settings page, every other build shows its date
    BUILD_NAME=""
    if [ "$GITHUB_EVENT_NAME" = "release" ]; then
        BUILD_NAME="$GITHUB_REF_NAME"
    fi

    # the port's modules/ copy is the one frozen; pimoroni-pico's genversion only writes it once
    cat << EOF > "$CI_BUILD_ROOT/micropython/ports/rp2/modules/version.py"
DATE="`date`"
BUILD="$BUILD_NAME"
MICROPYTHON_SHA="$MICROPYTHON_SHA"
PIMORONI_PICO_SHA="$PIMORONI_PICO_SHA"
EOF
}

function ci_cmake_configure {
    BOARD="artmatrix"
    TOOLS_DIR="$CI_BUILD_ROOT/tools"
    MICROPY_BOARD_DIR="$CI_PROJECT_ROOT/board"
    if [ ! -f "$MICROPY_BOARD_DIR/mpconfigboard.h" ]; then
        log_warning "Invalid board: \"$BOARD\". Run with ci_cmake_configure <board_name>."
        return 1
    fi
    BUILD_DIR="$CI_BUILD_ROOT/build-$BOARD"

    # fetched and copied here, not in ci_plugins_clone. CI checks out a fresh
    # project root each run, but restores the clone from the prepare-all cache,
    # which would otherwise keep main as it was when this script last changed
    git -C "$CI_BUILD_ROOT/artmatrix-plugins" fetch -q origin "$ARTMATRIX_PLUGINS_VERSION" || return 1
    git -C "$CI_BUILD_ROOT/artmatrix-plugins" checkout -q --detach FETCH_HEAD || return 1
    rm -rf "$CI_PROJECT_ROOT/firmware/lib/plugins"
    mkdir -p "$CI_PROJECT_ROOT/firmware/lib/plugins"
    for PLUGIN in "${BUNDLED_PLUGINS[@]}"; do
        cp -R "$CI_BUILD_ROOT/artmatrix-plugins/$PLUGIN" "$CI_PROJECT_ROOT/firmware/lib/plugins/" || return 1
    done

    # copies of the custom main.py and pages for the ROMFS, which the frozen
    # custom_install.py puts onto the filesystem, so the firmware-only .uf2
    # brings them too. main.py goes as main.txt, or the ROMFS build compiles it
    rm -rf "$CI_PROJECT_ROOT/romfs/custom"
    mkdir -p "$CI_PROJECT_ROOT/romfs/custom/html"
    cp "$CI_PROJECT_ROOT/firmware/main.py" "$CI_PROJECT_ROOT/romfs/custom/main.txt" || return 1
    cp "$CI_PROJECT_ROOT/firmware/html/settings.html" "$CI_PROJECT_ROOT/firmware/html/install.html" \
        "$CI_PROJECT_ROOT/romfs/custom/html/" || return 1

    cmake -S $CI_BUILD_ROOT/micropython/ports/rp2 -B "$BUILD_DIR" \
    -DPICOTOOL_FORCE_FETCH_FROM_GIT=1 \
    -DPICO_BUILD_DOCS=0 \
    -DPICO_NO_COPRO_DIS=1 \
    -DPICOTOOL_FETCH_FROM_GIT_PATH="$TOOLS_DIR/picotool" \
    -DPIMORONI_PICO_PATH="$CI_BUILD_ROOT/pimoroni-pico" \
    -DPICOVECTOR_MICROPYTHON_DIR="$CI_BUILD_ROOT/picovector-micropython" \
    -DPIMORONI_TOOLS_DIR="$TOOLS_DIR" \
    -DUSER_C_MODULES="$MICROPY_BOARD_DIR/usermodules.cmake" \
    -DMICROPY_BOARD_DIR="$MICROPY_BOARD_DIR" \
    -DMICROPY_BOARD="$BOARD" \
    -DCMAKE_C_COMPILER_LAUNCHER=ccache \
    -DCMAKE_CXX_COMPILER_LAUNCHER=ccache
}

function ci_cmake_build {
    BOARD="artmatrix"
    MICROPY_BOARD_DIR="$CI_PROJECT_ROOT/board"
    if [ ! -f "$MICROPY_BOARD_DIR/mpconfigboard.h" ]; then
        log_warning "Invalid board: \"$BOARD\". Run with ci_cmake_build <board_name>."
        return 1
    fi

    ci_genversion $BOARD

    BUILD_DIR="$CI_BUILD_ROOT/build-$BOARD"
    ccache --zero-stats || true
    cmake --build $BUILD_DIR -j 2 > "$BUILD_DIR/build.log" 2>&1
    BUILD_STATUS=$?
    cat "$BUILD_DIR/build.log"
    [ $BUILD_STATUS -eq 0 ] || return $BUILD_STATUS
    ccache --show-stats || true

    # ld only warns when a memory region gets a bogus length (e.g. a board that forgets
    # MICROPY_HW_FLASH_STORAGE_BYTES in mpconfigboard.cmake). The link "succeeds" and
    # produces a UF2 that bricks the board. Treat it as fatal.
    if grep -q "invalid length for memory region" "$BUILD_DIR/build.log"; then
        log_warning "Linker reported an invalid memory region length; firmware would be mislinked."
        grep "invalid length for memory region" "$BUILD_DIR/build.log"
        return 1
    fi

    if [ -z ${CI_RELEASE_FILENAME+x} ]; then
        CI_RELEASE_FILENAME=$BOARD
    fi

    log_inform "Copying -romfs.uf2 to $(pwd)/$CI_RELEASE_FILENAME.uf2"
    cp "$BUILD_DIR/firmware-romfs.uf2" $CI_RELEASE_FILENAME.uf2

    if [ -f "$BUILD_DIR/firmware-romfs-with-filesystem.uf2" ]; then
        log_inform "Copying -romfs-with-filesystem .uf2 to $(pwd)/$CI_RELEASE_FILENAME-with-filesystem.uf2"
        cp "$BUILD_DIR/firmware-romfs-with-filesystem.uf2" $CI_RELEASE_FILENAME-with-filesystem.uf2
    fi
}

if [ -z ${CI_USE_ENV+x} ] || [ -z ${CI_PROJECT_ROOT+x} ] || [ -z ${CI_BUILD_ROOT+x} ]; then
    SCRIPT_PATH=${BASH_SOURCE-$0}
    SCRIPT_PATH=$(dirname "$SCRIPT_PATH")
    CI_PROJECT_ROOT=$(realpath "$SCRIPT_PATH/..")
    CI_BUILD_ROOT=$(pwd)
fi

ci_debug
