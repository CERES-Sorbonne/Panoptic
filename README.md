# Panoptic 👀

[![PyPI - Version]( https://img.shields.io/pypi/v/panoptic.svg)](https://pypi.org/project/panoptic)
[![PyPI - Python Version](https://img.shields.io/pypi/pyversions/panoptic.svg)](https://pypi.org/project/panoptic)

This documentation is also available in [French](https://github.com/CERES-Sorbonne/Panoptic/blob/main/README-FR.md)

![Preview](https://github.com/CERES-Sorbonne/Panoptic/assets/10096711/8e6389c7-ee80-4e0f-95d8-790602bd028e)

## Table of Contents

1. [Description](#description)
2. [Installation](#installation)
    1. [Via pip](#via-pip)
    2. [Automatic Installation and Launch Scripts (recommended)](#automatic-installation-and-launch-scripts-recommended)
        1. [Windows](#windows)
        2. [Linux](#linux)
        3. [MacOS](#macos)
    3. [Docker Installation](#docker-installation)
    4. [Installation (development)](#installation-development)
3. [Documentation](https://panopticorg.github.io)
4. [License](#license)

## 1. Description <a id="description"></a>

Panoptic is a tool for exploring and annotating large image corpora, utilizing image analysis and machine learning tools to facilitate these tasks.

Since it requires deep learning libraries, it is recommended to use it on a computer with minimal computing capabilities.

> Warning: Panoptic is still in active development and currently only a prototype. You may encounter bugs, so we recommend using this tool only for testing and not relying on it for significant academic work.

## 2. Installation <a id="installation"></a>
### 2.1 Via pip <a id="via-pip"></a>
Recommended way if you already have Python!
We also recommend creating a virtualenv to avoid any existing conflicts. 
<p style="color: red;">
Regardless of your OS, you will need Python 3.10 or higher; we recommend using version 3.12.
</p>

<p style="color: red;">
If you are on MacOS, you may need to install the x-tools command line tools. Open a terminal and run the following command:
`xcode-select --install`
Once installed, you can continue with the Panoptic installation.
</p>

Generally, you just need to open a terminal and run the following commands to install and then launch Panoptic:

- `pip3 install panoptic`
- `panoptic`

Run `panoptic --db path/to/panoptic.db` (or a folder) to use another database than the default `~/.panoptic/panoptic.db`.

Settings (database, port, plugin watching, folders visible in the file explorer…) can also come from a TOML file: `panoptic --config panoptic.toml` or `PANOPTIC_CONFIG=panoptic.toml`, otherwise `~/.panoptic/panoptic_config.toml` when it exists. See [panoptic.example.toml](panoptic_back/panoptic.example.toml).

### 2.2 Automatic Installation and Launch Scripts (recommended) <a id="automatic-installation-and-launch-scripts-recommended"></a>
<p style="color: red;">
The script may ask for your password to install dependencies. This is necessary if you are missing system dependencies to install Panoptic (python, pip, and/or venv).
</p>

#### 2.2.1 Windows <a id="windows"></a>

We have a prebuilt [launcher hosted here: ](https://github.com/CERES-Sorbonne/Panoptic/blob/main/install/windows/panoptic.exe) you can use it to install and then launch Panoptic.
Note that you might have a warning message from windows but if you're here, we assume you trust us, if you don't you can still use the python installer!


#### 2.2.2 Linux <a id="linux"></a>
Here are the three commands to run to install Panoptic on Linux:
```bash
wget https://raw.githubusercontent.com/CERES-Sorbonne/Panoptic/refs/heads/main/install/start_panoptic_linux.sh -O start_panoptic_linux.sh
chmod +x start_panoptic_linux.sh
./start_panoptic_linux.sh
```

For more detailed steps:
1. Download the automatic installation and launch script for Panoptic by clicking the following link: [start_panoptic_linux.sh](https://raw.githubusercontent.com/CERES-Sorbonne/Panoptic/refs/heads/main/install/start_panoptic_linux.sh)
or directly from the terminal with the following command:
```bash
wget https://raw.githubusercontent.com/CERES-Sorbonne/Panoptic/refs/heads/main/install/start_panoptic_linux.sh -O start_panoptic_linux.sh
```
2. Make the script executable by using the file properties or with the following command:
```bash
chmod +x start_panoptic_linux.sh
```
3. Run the script (double-click the file or use the following command):
```bash
./start_panoptic_linux.sh
```

You can also specify Panoptic launch parameters using the following command:
```bash
./start_panoptic_linux.sh [-y|--yes|--assume-yes] [-r|--reinstall] [-s|--start-only] [-u|--uninstall] [--no-bin-copy] [--no-update-script] [-h|--help]
```
Available options are:
- `-y`, `--yes` or `--assume-yes`: Use this option to automatically accept all confirmation requests.
- `-r` or `--reinstall`: Use this option to reinstall Panoptic.
- `-s` or `--start-only`: Use this option to launch Panoptic without reinstalling.
- `-u` or `--uninstall`: Use this option to uninstall Panoptic (does not delete data or system dependencies).
- `--no-bin-copy`: Use this option to not copy the Panoptic launch script to the `/usr/local/bin` directory.
- `--no-update-script`: Use this option to not update the Panoptic launch script in the `/usr/local/bin` directory.
- `-h` or `--help`: Use this option to display help.

##### Post-installation
After installation, you can launch Panoptic using the following command:
```bash
start-panoptic
```
 
You can also specify Panoptic launch parameters using the following command:
```bash
start-panoptic [-y|--yes|--assume-yes] [-r|--reinstall] [-s|--start-only] [-u|--uninstall] [--no-bin-copy] [-no-update-script] [-h|--help]
```
Available options are:
- `-y`, `--yes` or `--assume-yes`: Use this option to automatically accept all confirmation requests.
- `-r` or `--reinstall`: Use this option to reinstall Panoptic.
- `-s` or `--start-only`: Use this option to launch Panoptic without reinstalling.
- `-u` or `--uninstall`: Use this option to uninstall Panoptic (does not delete data or system dependencies).
- `--no-bin-copy`: Use this option to not copy the Panoptic launch script to the `/usr/local/bin` directory.
- `--no-update-script`: Use this option to not update the Panoptic launch script in the `/usr/local/bin` directory.
- `-h` or `--help`: Use this option to display help.


#### 2.2.3 MacOS <a id="macos"></a>
Here are the three commands to run to install Panoptic on macOS:
```bash
curl -O https://raw.githubusercontent.com/CERES-Sorbonne/Panoptic/refs/heads/main/install/start_panoptic_mac.sh
chmod +x start_panoptic_mac.sh
./start_panoptic_mac.sh
```

For more detailed steps:
1. Download the automatic installation and launch script for Panoptic by clicking the following link: [start_panoptic_mac.sh](https://raw.githubusercontent.com/CERES-Sorbonne/Panoptic/refs/heads/main/install/start_panoptic_mac.sh)
2. Make the script executable by using the file properties or with the following command:
```bash
chmod +x start_panoptic_mac.sh
```
3. Run the script (double-click the file or use the following command):
```bash
./start_panoptic_mac.sh
```

#### Post-installation
After installation, you can launch Panoptic by going back to the folder where you executed the installation script and running the following command:
```bash
./start-panoptic.sh
```


### 2.3 Docker Installation <a id="docker-installation"></a>

If you encountered issues with the standard installation, or prefer using Docker, an image is available. First, you need to:

#### 2.3.1 Install Docker
- [On MacOS](https://docs.docker.com/desktop/install/mac-install/)
- [On Windows](https://docs.docker.com/desktop/install/windows-install/)
- [On Linux](https://docs.docker.com/desktop/install/linux-install/)

#### Differences from the Python version

In the Docker version, there is no small interface for adding folders or managing projects; you need to directly specify the folders to Docker to work with:

#### 2.3.2 Option 1: One folder for images and Panoptic data

This requires creating a special folder named "images" within the folder you provide to Panoptic as input. In the following example, you would need a folder named `images` inside `/path/to/your/folder`, resulting in `/path/to/your/folder/images`.

Then run the following command (with Docker already running):

```console
docker run -it -p 8000:8000 -v /path/to/your/folder:/data --name panoptic ceressorbonne/panoptic
```

#### 2.3.3 Option 2: Separate folders for images and Panoptic data

```console
docker run -it -p 8000:8000 \
-v /path/to/images:/images \
-v /path/to/panoptic/data:/data \
--name panoptic ceressorbonne/panoptic
```

Once launched, visit [http://127.0.0.1:8000](http://127.0.0.1:8000) in your browser to access Panoptic.

#### 2.3.4 Post-installation (Docker)

To relaunch Panoptic with Docker after the initial installation:

```console
docker start -ai panoptic
```

You can also specify Panoptic launch parameters as follows:

```console
docker run -it -p 8000:8000 -v /path/to/your/folder:/data --name panoptic ceressorbonne/panoptic [-y|--yes|--assume-yes] [-r|--reinstall] [-s|--start-only] [-u|--uninstall] [--no-bin-copy] [--no-update-script] [-h|--help]
```

Available options are the same as for the Linux installation.

### 2.4 Development Installation <a id="installation-development"></a>

If you want to contribute to Panoptic's development or test the latest unpublished features, you can clone the GitHub repository and install Panoptic in development mode.

#### 2.4.1 Backend Development Only

To test and modify the backend, we provide a pre-built frontend in the backend's `html` folder.
* Navigate to the `panoptic_back` folder.
* To install dependencies:
    - `pip3 install ../panoptic_datadb .` to simply use Panoptic.
    - `pip3 install -e ../panoptic_datadb -e .` (or `pip3 install -r requirements.txt`) for development.
    - with [uv](https://docs.astral.sh/uv/), `uv sync` installs both, plus the PanopticML dependencies.
* Run the backend with `python panoptic/main.py`.

#### 2.4.2 Frontend and Backend Development

1. First, complete the backend installation steps.
2. Navigate to the `panoptic_front` folder.
3. Run `npm install`.
4. Start the frontend server with `npm run dev`.
5. Before starting the backend, set the environment variable `PANOPTIC_ENV` to `DEV` to use the development frontend.



## License <a id="license"></a>
This project is licensed under the GNU-GPL3 - see the [LICENSE](https://github.com/CERES-Sorbonne/Panoptic/blob/main/LICENSE) file for details.
