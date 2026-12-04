const executablePath = process.env.SSAP_TEST_CHROMIUM
module.exports = {
  use: executablePath ? { launchOptions: { executablePath } } : { channel: 'chrome' },
}
