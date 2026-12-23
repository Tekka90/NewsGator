import js from '@eslint/js';
import svelte from 'eslint-plugin-svelte';
import globals from 'globals';
import ts from 'typescript-eslint';

// Quality gate config (scripts/quality.py). Findings are counted against
// quality-baseline.json; do not loosen rules to make the gate pass.
export default ts.config(
	{ ignores: ['build/', '.svelte-kit/', 'node_modules/', 'static/', 'eslint.config.js'] },
	js.configs.recommended,
	...ts.configs.recommended,
	...svelte.configs['flat/recommended'],
	{
		languageOptions: { globals: { ...globals.browser, ...globals.node } }
	},
	{
		files: ['**/*.svelte', '**/*.svelte.ts', '**/*.ts'],
		languageOptions: { parserOptions: { parser: ts.parser } }
	},
	{
		rules: {
			complexity: ['error', 15],
			'max-depth': ['error', 4],
			'max-params': ['error', 5],
			'no-console': 'error',
			'no-magic-numbers': [
				'error',
				{ ignore: [-1, 0, 1, 2], ignoreArrayIndexes: true, enforceConst: true }
			],
			eqeqeq: 'error',
			'no-var': 'error',
			'prefer-const': 'error'
		}
	},
	{
		files: ['**/*.test.ts', 'scripts/**'],
		rules: { 'no-magic-numbers': 'off', 'no-console': 'off' }
	}
);
