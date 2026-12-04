import { copyFileSync, existsSync, readFileSync, readdirSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'

const output = '../static/lightrag-graph'
const packages = JSON.parse(readFileSync('package-lock.json', 'utf8')).packages
const notices = []
for (const [directory, entry] of Object.entries(packages)) {
  if (!directory || entry.dev || !existsSync(directory)) continue
  const names = readdirSync(directory).filter((name) => /^(license|licence|copying|notice)([.-]|$)/i.test(name))
  const title = directory.split('node_modules/').at(-1) + '@' + entry.version
  const texts = names.sort().map((name) => readFileSync(join(directory, name), 'utf8').trim())
  notices.push([title, ...texts].join('\n\n'))
}
copyFileSync('LICENSE', join(output, 'LICENSE.txt'))
writeFileSync(join(output, 'THIRD-PARTY-NOTICES.txt'), notices.join('\n\n' + '-'.repeat(72) + '\n\n') + '\n')
