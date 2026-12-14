# geiger-counter
Small script for measuring dose rate in microsievert per hour with RadiationD-v1.1(CAJOE)

```
sudo apt-get update
sudo apt-get install git
git clone https://github.com/sedzinfo/geiger-counter.git
```

This script works with tinkerboard after installing and loading the relevant python GPIO library https://tinker-board.asus.com/doc_tb.html#gpio
```
sudo apt-get update
sudo apt-get install python-dev python3-dev
git clone http://github.com/TinkerBoard/gpio_lib_python.git
cd gpio_lib_python/
sudo python setup.py
sudo python3 setup.py install
```

It will also work with raspberry pi if you load the raspberry pi GPIO library
```
pip install RPi.GPIO
```

It uses prometheus so you will also need to setup a prometheus server localy, more information can be found in https://prometheus.io/. After installing prometheus you will need to edit the prometheus.yml configuration file to configure the server. You may find the prometheus.yml provided here helpful
```
cd
wget https://github.com/prometheus/prometheus/releases/download/v2.45.0/prometheus-2.45.0.linux-armv7.tar.gz
tar -xzvf prometheus-2.45.0.linux-armv7.tar.gz
cd prometheus-2.45.0.linux-armv7/
cp prometheus.yml prometheus.bak
cd
cp ~/geiger-counter/prometheus.yml ~/prometheus-2.45.0.linux-armv7/prometheus.yml
```
Start the script
```
cd geiger-counter/
python3 geiger.py
```
![Alt text](https://github.com/sedzinfo/geiger-counter/blob/main/screenshot/script.png)

Start prometheus
```
sudo /home/linaro/prometheus-2.45.0.linux-armv7/prometheus --config.file=/home/linaro/prometheus-2.45.0.linux-armv7/prometheus.yml --storage.tsdb.retention.time=5y &
```
Open a crontab
```
crontab -e
```
The configuration bellow will startup prometheus and the script automatically on system start

```
# Edit this file to introduce tasks to be run by cron.
# 
# Each task to run has to be defined through a single line
# indicating with different fields when the task will be run
# and what command to run for the task
# 
# To define the time you can provide concrete values for
# minute (m), hour (h), day of month (dom), month (mon),
# and day of week (dow) or use '*' in these fields (for 'any').
# 
# Notice that tasks will be started based on the cron's system
# daemon's notion of time and timezones.
# 
# Output of the crontab jobs (including errors) is sent through
# email to the user the crontab file belongs to (unless redirected).
# 
# For example, you can run a backup of all your user accounts
# at 5 a.m every week with:
# 0 5 * * 1 tar -zcf /var/backups/home.tgz /home/
# 
# For more information see the manual pages of crontab(5) and cron(8)
# 
# m h  dom mon dow   command

@reboot sudo /home/linaro/prometheus-2.45.0.linux-armv7/prometheus --config.file=/home/linaro/prometheus-2.45.0.linux-armv7/prometheus.yml --storage.tsdb.retention.time=5y &
@reboot sudo python3 /home/linaro/geiger-counter/geiger.py &
```

Finally you need to create a grafana account and use the grafana_configuration.json to create the graphs shown bellow

![Alt text](https://github.com/sedzinfo/geiger-counter/blob/main/screenshot/grafana.png)

## Desktop app

`geiger_gui.py` is a window with the readings of the counter: the dose rate of the last minute and its level, the averages of the last hour and the last 24 hours against their usual range, and a chart of the history, from the last hour to the last year. It reads them from Prometheus, so it runs on any computer that can reach the server, the board included. It needs only Python 3 with Tkinter (on Debian and Ubuntu: `sudo apt-get install python3-tk`).
```
python3 geiger_gui.py
```
The ⚙ Settings button sets the Prometheus server: http://pip1.crabdance.com:1508 by default, http://localhost:9090 on the board itself. The window keeps it for the next start in `~/.config/geiger-counter/settings.json` (`%APPDATA%\geiger-counter` on Windows, `~/Library/Application Support/geiger-counter` on macOS). `--url` sets the server for one run only.

The level compares the reading of the last minute with natural background radiation, which is 0.05 to 0.3 µSv/h in most places. The levels are a rough guide, not official limits:

| µSv/h | Level |
|---|---|
| below 0.3 | Normal background |
| 0.3 to 1 | Above normal background |
| 1 to 10 | High |
| 10 and above | Very high |

A minute without a single count means that the counter has just started or does not count. The usual range is the middle 90% of the hourly averages of the last 30 days. "A year at the 24-hour rate" is the average of the last 24 hours over the 8,766 hours of a year.

The window follows the light or dark theme of the system, and the button at the top right switches it. Keys: 1 to 6 choose the period of the chart, R refreshes, S opens the settings, T switches the theme.

![Desktop app, dark theme](https://github.com/sedzinfo/geiger-counter/blob/main/screenshot/gui.png)

![Desktop app, light theme](https://github.com/sedzinfo/geiger-counter/blob/main/screenshot/gui_light.png)

---

![Stars](https://img.shields.io/github/stars/sedzinfo/geiger-counter)
![Watchers](https://img.shields.io/github/watchers/sedzinfo/geiger-counter)
![Repo Size](https://img.shields.io/github/repo-size/sedzinfo/geiger-counter)
![Open Issues](https://img.shields.io/github/issues/sedzinfo/geiger-counter)
![Forks](https://img.shields.io/github/forks/sedzinfo/geiger-counter)
![Last Commit](https://img.shields.io/github/last-commit/sedzinfo/geiger-counter)
![Contributors](https://img.shields.io/github/contributors/sedzinfo/geiger-counter)
![License](https://img.shields.io/github/license/sedzinfo/geiger-counter)
![Release](https://img.shields.io/github/v/release/sedzinfo/geiger-counter)
![Workflow Status](https://img.shields.io/github/actions/workflow/status/sedzinfo/geiger-counter/main.yml)
