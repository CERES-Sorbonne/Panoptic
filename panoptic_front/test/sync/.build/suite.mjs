import { test } from "node:test";
import assert from "node:assert/strict";
//#region node_modules/@vue/shared/dist/shared.esm-bundler.js
/**
* @vue/shared v3.5.34
* (c) 2018-present Yuxi (Evan) You and Vue contributors
* @license MIT
**/
/* @__NO_SIDE_EFFECTS__ */
function makeMap(str) {
	const map = /* @__PURE__ */ Object.create(null);
	for (const key of str.split(",")) map[key] = 1;
	return (val) => val in map;
}
var EMPTY_OBJ = !!(process.env.NODE_ENV !== "production") ? Object.freeze({}) : {};
process.env.NODE_ENV !== "production" && Object.freeze([]);
var NOOP = () => {};
var isOn = (key) => key.charCodeAt(0) === 111 && key.charCodeAt(1) === 110 && (key.charCodeAt(2) > 122 || key.charCodeAt(2) < 97);
var isModelListener = (key) => key.startsWith("onUpdate:");
var extend = Object.assign;
var remove = (arr, el) => {
	const i = arr.indexOf(el);
	if (i > -1) arr.splice(i, 1);
};
var hasOwnProperty$1 = Object.prototype.hasOwnProperty;
var hasOwn = (val, key) => hasOwnProperty$1.call(val, key);
var isArray = Array.isArray;
var isMap = (val) => toTypeString(val) === "[object Map]";
var isSet = (val) => toTypeString(val) === "[object Set]";
var isFunction = (val) => typeof val === "function";
var isString = (val) => typeof val === "string";
var isSymbol = (val) => typeof val === "symbol";
var isObject = (val) => val !== null && typeof val === "object";
var isPromise = (val) => {
	return (isObject(val) || isFunction(val)) && isFunction(val.then) && isFunction(val.catch);
};
var objectToString = Object.prototype.toString;
var toTypeString = (value) => objectToString.call(value);
var toRawType = (value) => {
	return toTypeString(value).slice(8, -1);
};
var isPlainObject$1 = (val) => toTypeString(val) === "[object Object]";
var isIntegerKey = (key) => isString(key) && key !== "NaN" && key[0] !== "-" && "" + parseInt(key, 10) === key;
var cacheStringFunction = (fn) => {
	const cache = /* @__PURE__ */ Object.create(null);
	return ((str) => {
		return cache[str] || (cache[str] = fn(str));
	});
};
var capitalize = cacheStringFunction((str) => {
	return str.charAt(0).toUpperCase() + str.slice(1);
});
var hasChanged = (value, oldValue) => !Object.is(value, oldValue);
var def = (obj, key, value, writable = false) => {
	Object.defineProperty(obj, key, {
		configurable: true,
		enumerable: false,
		writable,
		value
	});
};
var _globalThis;
var getGlobalThis = () => {
	return _globalThis || (_globalThis = typeof globalThis !== "undefined" ? globalThis : typeof self !== "undefined" ? self : typeof window !== "undefined" ? window : typeof global !== "undefined" ? global : {});
};
function normalizeStyle(value) {
	if (isArray(value)) {
		const res = {};
		for (let i = 0; i < value.length; i++) {
			const item = value[i];
			const normalized = isString(item) ? parseStringStyle(item) : normalizeStyle(item);
			if (normalized) for (const key in normalized) res[key] = normalized[key];
		}
		return res;
	} else if (isString(value) || isObject(value)) return value;
}
var listDelimiterRE = /;(?![^(]*\))/g;
var propertyDelimiterRE = /:([^]+)/;
var styleCommentRE = /\/\*[^]*?\*\//g;
function parseStringStyle(cssText) {
	const ret = {};
	cssText.replace(styleCommentRE, "").split(listDelimiterRE).forEach((item) => {
		if (item) {
			const tmp = item.split(propertyDelimiterRE);
			tmp.length > 1 && (ret[tmp[0].trim()] = tmp[1].trim());
		}
	});
	return ret;
}
function normalizeClass(value) {
	let res = "";
	if (isString(value)) res = value;
	else if (isArray(value)) for (let i = 0; i < value.length; i++) {
		const normalized = normalizeClass(value[i]);
		if (normalized) res += normalized + " ";
	}
	else if (isObject(value)) {
		for (const name in value) if (value[name]) res += name + " ";
	}
	return res.trim();
}
//#endregion
//#region node_modules/@vue/reactivity/dist/reactivity.esm-bundler.js
/**
* @vue/reactivity v3.5.34
* (c) 2018-present Yuxi (Evan) You and Vue contributors
* @license MIT
**/
function warn$2(msg, ...args) {
	console.warn(`[Vue warn] ${msg}`, ...args);
}
var activeEffectScope;
var EffectScope = class {
	constructor(detached = false) {
		this.detached = detached;
		/**
		* @internal
		*/
		this._active = true;
		/**
		* @internal track `on` calls, allow `on` call multiple times
		*/
		this._on = 0;
		/**
		* @internal
		*/
		this.effects = [];
		/**
		* @internal
		*/
		this.cleanups = [];
		this._isPaused = false;
		this._warnOnRun = true;
		this.__v_skip = true;
		if (!detached && activeEffectScope) if (activeEffectScope.active) {
			this.parent = activeEffectScope;
			this.index = (activeEffectScope.scopes || (activeEffectScope.scopes = [])).push(this) - 1;
		} else {
			this._active = false;
			this._warnOnRun = false;
		}
	}
	get active() {
		return this._active;
	}
	pause() {
		if (this._active) {
			this._isPaused = true;
			let i, l;
			if (this.scopes) for (i = 0, l = this.scopes.length; i < l; i++) this.scopes[i].pause();
			for (i = 0, l = this.effects.length; i < l; i++) this.effects[i].pause();
		}
	}
	/**
	* Resumes the effect scope, including all child scopes and effects.
	*/
	resume() {
		if (this._active) {
			if (this._isPaused) {
				this._isPaused = false;
				let i, l;
				if (this.scopes) for (i = 0, l = this.scopes.length; i < l; i++) this.scopes[i].resume();
				for (i = 0, l = this.effects.length; i < l; i++) this.effects[i].resume();
			}
		}
	}
	run(fn) {
		if (this._active) {
			const currentEffectScope = activeEffectScope;
			try {
				activeEffectScope = this;
				return fn();
			} finally {
				activeEffectScope = currentEffectScope;
			}
		} else if (!!(process.env.NODE_ENV !== "production") && this._warnOnRun) warn$2(`cannot run an inactive effect scope.`);
	}
	/**
	* This should only be called on non-detached scopes
	* @internal
	*/
	on() {
		if (++this._on === 1) {
			this.prevScope = activeEffectScope;
			activeEffectScope = this;
		}
	}
	/**
	* This should only be called on non-detached scopes
	* @internal
	*/
	off() {
		if (this._on > 0 && --this._on === 0) {
			if (activeEffectScope === this) activeEffectScope = this.prevScope;
			else {
				let current = activeEffectScope;
				while (current) {
					if (current.prevScope === this) {
						current.prevScope = this.prevScope;
						break;
					}
					current = current.prevScope;
				}
			}
			this.prevScope = void 0;
		}
	}
	stop(fromParent) {
		if (this._active) {
			this._active = false;
			let i, l;
			for (i = 0, l = this.effects.length; i < l; i++) this.effects[i].stop();
			this.effects.length = 0;
			for (i = 0, l = this.cleanups.length; i < l; i++) this.cleanups[i]();
			this.cleanups.length = 0;
			if (this.scopes) {
				for (i = 0, l = this.scopes.length; i < l; i++) this.scopes[i].stop(true);
				this.scopes.length = 0;
			}
			if (!this.detached && this.parent && !fromParent) {
				const last = this.parent.scopes.pop();
				if (last && last !== this) {
					this.parent.scopes[this.index] = last;
					last.index = this.index;
				}
			}
			this.parent = void 0;
		}
	}
};
function effectScope(detached) {
	return new EffectScope(detached);
}
function getCurrentScope() {
	return activeEffectScope;
}
function onScopeDispose(fn, failSilently = false) {
	if (activeEffectScope) activeEffectScope.cleanups.push(fn);
	else if (!!(process.env.NODE_ENV !== "production") && !failSilently) warn$2(`onScopeDispose() is called when there is no active effect scope to be associated with.`);
}
var activeSub;
var pausedQueueEffects = /* @__PURE__ */ new WeakSet();
var ReactiveEffect = class {
	constructor(fn) {
		this.fn = fn;
		/**
		* @internal
		*/
		this.deps = void 0;
		/**
		* @internal
		*/
		this.depsTail = void 0;
		/**
		* @internal
		*/
		this.flags = 5;
		/**
		* @internal
		*/
		this.next = void 0;
		/**
		* @internal
		*/
		this.cleanup = void 0;
		this.scheduler = void 0;
		if (activeEffectScope) if (activeEffectScope.active) activeEffectScope.effects.push(this);
		else this.flags &= -2;
	}
	pause() {
		this.flags |= 64;
	}
	resume() {
		if (this.flags & 64) {
			this.flags &= -65;
			if (pausedQueueEffects.has(this)) {
				pausedQueueEffects.delete(this);
				this.trigger();
			}
		}
	}
	/**
	* @internal
	*/
	notify() {
		if (this.flags & 2 && !(this.flags & 32)) return;
		if (!(this.flags & 8)) batch(this);
	}
	run() {
		if (!(this.flags & 1)) return this.fn();
		this.flags |= 2;
		cleanupEffect(this);
		prepareDeps(this);
		const prevEffect = activeSub;
		const prevShouldTrack = shouldTrack;
		activeSub = this;
		shouldTrack = true;
		try {
			return this.fn();
		} finally {
			if (!!(process.env.NODE_ENV !== "production") && activeSub !== this) warn$2("Active effect was not restored correctly - this is likely a Vue internal bug.");
			cleanupDeps(this);
			activeSub = prevEffect;
			shouldTrack = prevShouldTrack;
			this.flags &= -3;
		}
	}
	stop() {
		if (this.flags & 1) {
			for (let link = this.deps; link; link = link.nextDep) removeSub(link);
			this.deps = this.depsTail = void 0;
			cleanupEffect(this);
			this.onStop && this.onStop();
			this.flags &= -2;
		}
	}
	trigger() {
		if (this.flags & 64) pausedQueueEffects.add(this);
		else if (this.scheduler) this.scheduler();
		else this.runIfDirty();
	}
	/**
	* @internal
	*/
	runIfDirty() {
		if (isDirty(this)) this.run();
	}
	get dirty() {
		return isDirty(this);
	}
};
var batchDepth = 0;
var batchedSub;
var batchedComputed;
function batch(sub, isComputed = false) {
	sub.flags |= 8;
	if (isComputed) {
		sub.next = batchedComputed;
		batchedComputed = sub;
		return;
	}
	sub.next = batchedSub;
	batchedSub = sub;
}
function startBatch() {
	batchDepth++;
}
function endBatch() {
	if (--batchDepth > 0) return;
	if (batchedComputed) {
		let e = batchedComputed;
		batchedComputed = void 0;
		while (e) {
			const next = e.next;
			e.next = void 0;
			e.flags &= -9;
			e = next;
		}
	}
	let error;
	while (batchedSub) {
		let e = batchedSub;
		batchedSub = void 0;
		while (e) {
			const next = e.next;
			e.next = void 0;
			e.flags &= -9;
			if (e.flags & 1) try {
				e.trigger();
			} catch (err) {
				if (!error) error = err;
			}
			e = next;
		}
	}
	if (error) throw error;
}
function prepareDeps(sub) {
	for (let link = sub.deps; link; link = link.nextDep) {
		link.version = -1;
		link.prevActiveLink = link.dep.activeLink;
		link.dep.activeLink = link;
	}
}
function cleanupDeps(sub) {
	let head;
	let tail = sub.depsTail;
	let link = tail;
	while (link) {
		const prev = link.prevDep;
		if (link.version === -1) {
			if (link === tail) tail = prev;
			removeSub(link);
			removeDep(link);
		} else head = link;
		link.dep.activeLink = link.prevActiveLink;
		link.prevActiveLink = void 0;
		link = prev;
	}
	sub.deps = head;
	sub.depsTail = tail;
}
function isDirty(sub) {
	for (let link = sub.deps; link; link = link.nextDep) if (link.dep.version !== link.version || link.dep.computed && (refreshComputed(link.dep.computed) || link.dep.version !== link.version)) return true;
	if (sub._dirty) return true;
	return false;
}
function refreshComputed(computed) {
	if (computed.flags & 4 && !(computed.flags & 16)) return;
	computed.flags &= -17;
	if (computed.globalVersion === globalVersion) return;
	computed.globalVersion = globalVersion;
	if (!computed.isSSR && computed.flags & 128 && (!computed.deps && !computed._dirty || !isDirty(computed))) return;
	computed.flags |= 2;
	const dep = computed.dep;
	const prevSub = activeSub;
	const prevShouldTrack = shouldTrack;
	activeSub = computed;
	shouldTrack = true;
	try {
		prepareDeps(computed);
		const value = computed.fn(computed._value);
		if (dep.version === 0 || hasChanged(value, computed._value)) {
			computed.flags |= 128;
			computed._value = value;
			dep.version++;
		}
	} catch (err) {
		dep.version++;
		throw err;
	} finally {
		activeSub = prevSub;
		shouldTrack = prevShouldTrack;
		cleanupDeps(computed);
		computed.flags &= -3;
	}
}
function removeSub(link, soft = false) {
	const { dep, prevSub, nextSub } = link;
	if (prevSub) {
		prevSub.nextSub = nextSub;
		link.prevSub = void 0;
	}
	if (nextSub) {
		nextSub.prevSub = prevSub;
		link.nextSub = void 0;
	}
	if (!!(process.env.NODE_ENV !== "production") && dep.subsHead === link) dep.subsHead = nextSub;
	if (dep.subs === link) {
		dep.subs = prevSub;
		if (!prevSub && dep.computed) {
			dep.computed.flags &= -5;
			for (let l = dep.computed.deps; l; l = l.nextDep) removeSub(l, true);
		}
	}
	if (!soft && !--dep.sc && dep.map) dep.map.delete(dep.key);
}
function removeDep(link) {
	const { prevDep, nextDep } = link;
	if (prevDep) {
		prevDep.nextDep = nextDep;
		link.prevDep = void 0;
	}
	if (nextDep) {
		nextDep.prevDep = prevDep;
		link.nextDep = void 0;
	}
}
var shouldTrack = true;
var trackStack = [];
function pauseTracking() {
	trackStack.push(shouldTrack);
	shouldTrack = false;
}
function resetTracking() {
	const last = trackStack.pop();
	shouldTrack = last === void 0 ? true : last;
}
function cleanupEffect(e) {
	const { cleanup } = e;
	e.cleanup = void 0;
	if (cleanup) {
		const prevSub = activeSub;
		activeSub = void 0;
		try {
			cleanup();
		} finally {
			activeSub = prevSub;
		}
	}
}
var globalVersion = 0;
var Link = class {
	constructor(sub, dep) {
		this.sub = sub;
		this.dep = dep;
		this.version = dep.version;
		this.nextDep = this.prevDep = this.nextSub = this.prevSub = this.prevActiveLink = void 0;
	}
};
var Dep = class {
	constructor(computed) {
		this.computed = computed;
		this.version = 0;
		/**
		* Link between this dep and the current active effect
		*/
		this.activeLink = void 0;
		/**
		* Doubly linked list representing the subscribing effects (tail)
		*/
		this.subs = void 0;
		/**
		* For object property deps cleanup
		*/
		this.map = void 0;
		this.key = void 0;
		/**
		* Subscriber counter
		*/
		this.sc = 0;
		/**
		* @internal
		*/
		this.__v_skip = true;
		if (!!(process.env.NODE_ENV !== "production")) this.subsHead = void 0;
	}
	track(debugInfo) {
		if (!activeSub || !shouldTrack || activeSub === this.computed) return;
		let link = this.activeLink;
		if (link === void 0 || link.sub !== activeSub) {
			link = this.activeLink = new Link(activeSub, this);
			if (!activeSub.deps) activeSub.deps = activeSub.depsTail = link;
			else {
				link.prevDep = activeSub.depsTail;
				activeSub.depsTail.nextDep = link;
				activeSub.depsTail = link;
			}
			addSub(link);
		} else if (link.version === -1) {
			link.version = this.version;
			if (link.nextDep) {
				const next = link.nextDep;
				next.prevDep = link.prevDep;
				if (link.prevDep) link.prevDep.nextDep = next;
				link.prevDep = activeSub.depsTail;
				link.nextDep = void 0;
				activeSub.depsTail.nextDep = link;
				activeSub.depsTail = link;
				if (activeSub.deps === link) activeSub.deps = next;
			}
		}
		if (!!(process.env.NODE_ENV !== "production") && activeSub.onTrack) activeSub.onTrack(extend({ effect: activeSub }, debugInfo));
		return link;
	}
	trigger(debugInfo) {
		this.version++;
		globalVersion++;
		this.notify(debugInfo);
	}
	notify(debugInfo) {
		startBatch();
		try {
			if (!!(process.env.NODE_ENV !== "production")) {
				for (let head = this.subsHead; head; head = head.nextSub) if (head.sub.onTrigger && !(head.sub.flags & 8)) head.sub.onTrigger(extend({ effect: head.sub }, debugInfo));
			}
			for (let link = this.subs; link; link = link.prevSub) if (link.sub.notify()) link.sub.dep.notify();
		} finally {
			endBatch();
		}
	}
};
function addSub(link) {
	link.dep.sc++;
	if (link.sub.flags & 4) {
		const computed = link.dep.computed;
		if (computed && !link.dep.subs) {
			computed.flags |= 20;
			for (let l = computed.deps; l; l = l.nextDep) addSub(l);
		}
		const currentTail = link.dep.subs;
		if (currentTail !== link) {
			link.prevSub = currentTail;
			if (currentTail) currentTail.nextSub = link;
		}
		if (!!(process.env.NODE_ENV !== "production") && link.dep.subsHead === void 0) link.dep.subsHead = link;
		link.dep.subs = link;
	}
}
var targetMap = /* @__PURE__ */ new WeakMap();
var ITERATE_KEY = /* @__PURE__ */ Symbol(!!(process.env.NODE_ENV !== "production") ? "Object iterate" : "");
var MAP_KEY_ITERATE_KEY = /* @__PURE__ */ Symbol(!!(process.env.NODE_ENV !== "production") ? "Map keys iterate" : "");
var ARRAY_ITERATE_KEY = /* @__PURE__ */ Symbol(!!(process.env.NODE_ENV !== "production") ? "Array iterate" : "");
function track(target, type, key) {
	if (shouldTrack && activeSub) {
		let depsMap = targetMap.get(target);
		if (!depsMap) targetMap.set(target, depsMap = /* @__PURE__ */ new Map());
		let dep = depsMap.get(key);
		if (!dep) {
			depsMap.set(key, dep = new Dep());
			dep.map = depsMap;
			dep.key = key;
		}
		if (!!(process.env.NODE_ENV !== "production")) dep.track({
			target,
			type,
			key
		});
		else dep.track();
	}
}
function trigger(target, type, key, newValue, oldValue, oldTarget) {
	const depsMap = targetMap.get(target);
	if (!depsMap) {
		globalVersion++;
		return;
	}
	const run = (dep) => {
		if (dep) if (!!(process.env.NODE_ENV !== "production")) dep.trigger({
			target,
			type,
			key,
			newValue,
			oldValue,
			oldTarget
		});
		else dep.trigger();
	};
	startBatch();
	if (type === "clear") depsMap.forEach(run);
	else {
		const targetIsArray = isArray(target);
		const isArrayIndex = targetIsArray && isIntegerKey(key);
		if (targetIsArray && key === "length") {
			const newLength = Number(newValue);
			depsMap.forEach((dep, key2) => {
				if (key2 === "length" || key2 === ARRAY_ITERATE_KEY || !isSymbol(key2) && key2 >= newLength) run(dep);
			});
		} else {
			if (key !== void 0 || depsMap.has(void 0)) run(depsMap.get(key));
			if (isArrayIndex) run(depsMap.get(ARRAY_ITERATE_KEY));
			switch (type) {
				case "add":
					if (!targetIsArray) {
						run(depsMap.get(ITERATE_KEY));
						if (isMap(target)) run(depsMap.get(MAP_KEY_ITERATE_KEY));
					} else if (isArrayIndex) run(depsMap.get("length"));
					break;
				case "delete":
					if (!targetIsArray) {
						run(depsMap.get(ITERATE_KEY));
						if (isMap(target)) run(depsMap.get(MAP_KEY_ITERATE_KEY));
					}
					break;
				case "set":
					if (isMap(target)) run(depsMap.get(ITERATE_KEY));
					break;
			}
		}
	}
	endBatch();
}
function getDepFromReactive(object, key) {
	const depMap = targetMap.get(object);
	return depMap && depMap.get(key);
}
function reactiveReadArray(array) {
	const raw = /* @__PURE__ */ toRaw(array);
	if (raw === array) return raw;
	track(raw, "iterate", ARRAY_ITERATE_KEY);
	return /* @__PURE__ */ isShallow(array) ? raw : raw.map(toReactive);
}
function shallowReadArray(arr) {
	track(arr = /* @__PURE__ */ toRaw(arr), "iterate", ARRAY_ITERATE_KEY);
	return arr;
}
function toWrapped(target, item) {
	if (/* @__PURE__ */ isReadonly$1(target)) return /* @__PURE__ */ isReactive(target) ? toReadonly(toReactive(item)) : toReadonly(item);
	return toReactive(item);
}
var arrayInstrumentations = {
	__proto__: null,
	[Symbol.iterator]() {
		return iterator(this, Symbol.iterator, (item) => toWrapped(this, item));
	},
	concat(...args) {
		return reactiveReadArray(this).concat(...args.map((x) => isArray(x) ? reactiveReadArray(x) : x));
	},
	entries() {
		return iterator(this, "entries", (value) => {
			value[1] = toWrapped(this, value[1]);
			return value;
		});
	},
	every(fn, thisArg) {
		return apply(this, "every", fn, thisArg, void 0, arguments);
	},
	filter(fn, thisArg) {
		return apply(this, "filter", fn, thisArg, (v) => v.map((item) => toWrapped(this, item)), arguments);
	},
	find(fn, thisArg) {
		return apply(this, "find", fn, thisArg, (item) => toWrapped(this, item), arguments);
	},
	findIndex(fn, thisArg) {
		return apply(this, "findIndex", fn, thisArg, void 0, arguments);
	},
	findLast(fn, thisArg) {
		return apply(this, "findLast", fn, thisArg, (item) => toWrapped(this, item), arguments);
	},
	findLastIndex(fn, thisArg) {
		return apply(this, "findLastIndex", fn, thisArg, void 0, arguments);
	},
	forEach(fn, thisArg) {
		return apply(this, "forEach", fn, thisArg, void 0, arguments);
	},
	includes(...args) {
		return searchProxy(this, "includes", args);
	},
	indexOf(...args) {
		return searchProxy(this, "indexOf", args);
	},
	join(separator) {
		return reactiveReadArray(this).join(separator);
	},
	lastIndexOf(...args) {
		return searchProxy(this, "lastIndexOf", args);
	},
	map(fn, thisArg) {
		return apply(this, "map", fn, thisArg, void 0, arguments);
	},
	pop() {
		return noTracking(this, "pop");
	},
	push(...args) {
		return noTracking(this, "push", args);
	},
	reduce(fn, ...args) {
		return reduce(this, "reduce", fn, args);
	},
	reduceRight(fn, ...args) {
		return reduce(this, "reduceRight", fn, args);
	},
	shift() {
		return noTracking(this, "shift");
	},
	some(fn, thisArg) {
		return apply(this, "some", fn, thisArg, void 0, arguments);
	},
	splice(...args) {
		return noTracking(this, "splice", args);
	},
	toReversed() {
		return reactiveReadArray(this).toReversed();
	},
	toSorted(comparer) {
		return reactiveReadArray(this).toSorted(comparer);
	},
	toSpliced(...args) {
		return reactiveReadArray(this).toSpliced(...args);
	},
	unshift(...args) {
		return noTracking(this, "unshift", args);
	},
	values() {
		return iterator(this, "values", (item) => toWrapped(this, item));
	}
};
function iterator(self, method, wrapValue) {
	const arr = shallowReadArray(self);
	const iter = arr[method]();
	if (arr !== self && !/* @__PURE__ */ isShallow(self)) {
		iter._next = iter.next;
		iter.next = () => {
			const result = iter._next();
			if (!result.done) result.value = wrapValue(result.value);
			return result;
		};
	}
	return iter;
}
var arrayProto = Array.prototype;
function apply(self, method, fn, thisArg, wrappedRetFn, args) {
	const arr = shallowReadArray(self);
	const needsWrap = arr !== self && !/* @__PURE__ */ isShallow(self);
	const methodFn = arr[method];
	if (methodFn !== arrayProto[method]) {
		const result2 = methodFn.apply(self, args);
		return needsWrap ? toReactive(result2) : result2;
	}
	let wrappedFn = fn;
	if (arr !== self) {
		if (needsWrap) wrappedFn = function(item, index) {
			return fn.call(this, toWrapped(self, item), index, self);
		};
		else if (fn.length > 2) wrappedFn = function(item, index) {
			return fn.call(this, item, index, self);
		};
	}
	const result = methodFn.call(arr, wrappedFn, thisArg);
	return needsWrap && wrappedRetFn ? wrappedRetFn(result) : result;
}
function reduce(self, method, fn, args) {
	const arr = shallowReadArray(self);
	const needsWrap = arr !== self && !/* @__PURE__ */ isShallow(self);
	let wrappedFn = fn;
	let wrapInitialAccumulator = false;
	if (arr !== self) {
		if (needsWrap) {
			wrapInitialAccumulator = args.length === 0;
			wrappedFn = function(acc, item, index) {
				if (wrapInitialAccumulator) {
					wrapInitialAccumulator = false;
					acc = toWrapped(self, acc);
				}
				return fn.call(this, acc, toWrapped(self, item), index, self);
			};
		} else if (fn.length > 3) wrappedFn = function(acc, item, index) {
			return fn.call(this, acc, item, index, self);
		};
	}
	const result = arr[method](wrappedFn, ...args);
	return wrapInitialAccumulator ? toWrapped(self, result) : result;
}
function searchProxy(self, method, args) {
	const arr = /* @__PURE__ */ toRaw(self);
	track(arr, "iterate", ARRAY_ITERATE_KEY);
	const res = arr[method](...args);
	if ((res === -1 || res === false) && /* @__PURE__ */ isProxy(args[0])) {
		args[0] = /* @__PURE__ */ toRaw(args[0]);
		return arr[method](...args);
	}
	return res;
}
function noTracking(self, method, args = []) {
	pauseTracking();
	startBatch();
	const res = (/* @__PURE__ */ toRaw(self))[method].apply(self, args);
	endBatch();
	resetTracking();
	return res;
}
var isNonTrackableKeys = /* @__PURE__ */ makeMap(`__proto__,__v_isRef,__isVue`);
var builtInSymbols = new Set(/* @__PURE__ */ Object.getOwnPropertyNames(Symbol).filter((key) => key !== "arguments" && key !== "caller").map((key) => Symbol[key]).filter(isSymbol));
function hasOwnProperty(key) {
	if (!isSymbol(key)) key = String(key);
	const obj = /* @__PURE__ */ toRaw(this);
	track(obj, "has", key);
	return obj.hasOwnProperty(key);
}
var BaseReactiveHandler = class {
	constructor(_isReadonly = false, _isShallow = false) {
		this._isReadonly = _isReadonly;
		this._isShallow = _isShallow;
	}
	get(target, key, receiver) {
		if (key === "__v_skip") return target["__v_skip"];
		const isReadonly2 = this._isReadonly, isShallow2 = this._isShallow;
		if (key === "__v_isReactive") return !isReadonly2;
		else if (key === "__v_isReadonly") return isReadonly2;
		else if (key === "__v_isShallow") return isShallow2;
		else if (key === "__v_raw") {
			if (receiver === (isReadonly2 ? isShallow2 ? shallowReadonlyMap : readonlyMap : isShallow2 ? shallowReactiveMap : reactiveMap).get(target) || Object.getPrototypeOf(target) === Object.getPrototypeOf(receiver)) return target;
			return;
		}
		const targetIsArray = isArray(target);
		if (!isReadonly2) {
			let fn;
			if (targetIsArray && (fn = arrayInstrumentations[key])) return fn;
			if (key === "hasOwnProperty") return hasOwnProperty;
		}
		const res = Reflect.get(target, key, /* @__PURE__ */ isRef(target) ? target : receiver);
		if (isSymbol(key) ? builtInSymbols.has(key) : isNonTrackableKeys(key)) return res;
		if (!isReadonly2) track(target, "get", key);
		if (isShallow2) return res;
		if (/* @__PURE__ */ isRef(res)) {
			const value = targetIsArray && isIntegerKey(key) ? res : res.value;
			return isReadonly2 && isObject(value) ? /* @__PURE__ */ readonly(value) : value;
		}
		if (isObject(res)) return isReadonly2 ? /* @__PURE__ */ readonly(res) : /* @__PURE__ */ reactive(res);
		return res;
	}
};
var MutableReactiveHandler = class extends BaseReactiveHandler {
	constructor(isShallow2 = false) {
		super(false, isShallow2);
	}
	set(target, key, value, receiver) {
		let oldValue = target[key];
		const isArrayWithIntegerKey = isArray(target) && isIntegerKey(key);
		if (!this._isShallow) {
			const isOldValueReadonly = /* @__PURE__ */ isReadonly$1(oldValue);
			if (!/* @__PURE__ */ isShallow(value) && !/* @__PURE__ */ isReadonly$1(value)) {
				oldValue = /* @__PURE__ */ toRaw(oldValue);
				value = /* @__PURE__ */ toRaw(value);
			}
			if (!isArrayWithIntegerKey && /* @__PURE__ */ isRef(oldValue) && !/* @__PURE__ */ isRef(value)) if (isOldValueReadonly) {
				if (!!(process.env.NODE_ENV !== "production")) warn$2(`Set operation on key "${String(key)}" failed: target is readonly.`, target[key]);
				return true;
			} else {
				oldValue.value = value;
				return true;
			}
		}
		const hadKey = isArrayWithIntegerKey ? Number(key) < target.length : hasOwn(target, key);
		const result = Reflect.set(target, key, value, /* @__PURE__ */ isRef(target) ? target : receiver);
		if (target === /* @__PURE__ */ toRaw(receiver)) {
			if (!hadKey) trigger(target, "add", key, value);
			else if (hasChanged(value, oldValue)) trigger(target, "set", key, value, oldValue);
		}
		return result;
	}
	deleteProperty(target, key) {
		const hadKey = hasOwn(target, key);
		const oldValue = target[key];
		const result = Reflect.deleteProperty(target, key);
		if (result && hadKey) trigger(target, "delete", key, void 0, oldValue);
		return result;
	}
	has(target, key) {
		const result = Reflect.has(target, key);
		if (!isSymbol(key) || !builtInSymbols.has(key)) track(target, "has", key);
		return result;
	}
	ownKeys(target) {
		track(target, "iterate", isArray(target) ? "length" : ITERATE_KEY);
		return Reflect.ownKeys(target);
	}
};
var ReadonlyReactiveHandler = class extends BaseReactiveHandler {
	constructor(isShallow2 = false) {
		super(true, isShallow2);
	}
	set(target, key) {
		if (!!(process.env.NODE_ENV !== "production")) warn$2(`Set operation on key "${String(key)}" failed: target is readonly.`, target);
		return true;
	}
	deleteProperty(target, key) {
		if (!!(process.env.NODE_ENV !== "production")) warn$2(`Delete operation on key "${String(key)}" failed: target is readonly.`, target);
		return true;
	}
};
var mutableHandlers = /* @__PURE__ */ new MutableReactiveHandler();
var readonlyHandlers = /* @__PURE__ */ new ReadonlyReactiveHandler();
var shallowReadonlyHandlers = /* @__PURE__ */ new ReadonlyReactiveHandler(true);
var toShallow = (value) => value;
var getProto = (v) => Reflect.getPrototypeOf(v);
function createIterableMethod(method, isReadonly2, isShallow2) {
	return function(...args) {
		const target = this["__v_raw"];
		const rawTarget = /* @__PURE__ */ toRaw(target);
		const targetIsMap = isMap(rawTarget);
		const isPair = method === "entries" || method === Symbol.iterator && targetIsMap;
		const isKeyOnly = method === "keys" && targetIsMap;
		const innerIterator = target[method](...args);
		const wrap = isShallow2 ? toShallow : isReadonly2 ? toReadonly : toReactive;
		!isReadonly2 && track(rawTarget, "iterate", isKeyOnly ? MAP_KEY_ITERATE_KEY : ITERATE_KEY);
		return extend(Object.create(innerIterator), { next() {
			const { value, done } = innerIterator.next();
			return done ? {
				value,
				done
			} : {
				value: isPair ? [wrap(value[0]), wrap(value[1])] : wrap(value),
				done
			};
		} });
	};
}
function createReadonlyMethod(type) {
	return function(...args) {
		if (!!(process.env.NODE_ENV !== "production")) {
			const key = args[0] ? `on key "${args[0]}" ` : ``;
			warn$2(`${capitalize(type)} operation ${key}failed: target is readonly.`, /* @__PURE__ */ toRaw(this));
		}
		return type === "delete" ? false : type === "clear" ? void 0 : this;
	};
}
function createInstrumentations(readonly, shallow) {
	const instrumentations = {
		get(key) {
			const target = this["__v_raw"];
			const rawTarget = /* @__PURE__ */ toRaw(target);
			const rawKey = /* @__PURE__ */ toRaw(key);
			if (!readonly) {
				if (hasChanged(key, rawKey)) track(rawTarget, "get", key);
				track(rawTarget, "get", rawKey);
			}
			const { has } = getProto(rawTarget);
			const wrap = shallow ? toShallow : readonly ? toReadonly : toReactive;
			if (has.call(rawTarget, key)) return wrap(target.get(key));
			else if (has.call(rawTarget, rawKey)) return wrap(target.get(rawKey));
			else if (target !== rawTarget) target.get(key);
		},
		get size() {
			const target = this["__v_raw"];
			!readonly && track(/* @__PURE__ */ toRaw(target), "iterate", ITERATE_KEY);
			return target.size;
		},
		has(key) {
			const target = this["__v_raw"];
			const rawTarget = /* @__PURE__ */ toRaw(target);
			const rawKey = /* @__PURE__ */ toRaw(key);
			if (!readonly) {
				if (hasChanged(key, rawKey)) track(rawTarget, "has", key);
				track(rawTarget, "has", rawKey);
			}
			return key === rawKey ? target.has(key) : target.has(key) || target.has(rawKey);
		},
		forEach(callback, thisArg) {
			const observed = this;
			const target = observed["__v_raw"];
			const rawTarget = /* @__PURE__ */ toRaw(target);
			const wrap = shallow ? toShallow : readonly ? toReadonly : toReactive;
			!readonly && track(rawTarget, "iterate", ITERATE_KEY);
			return target.forEach((value, key) => {
				return callback.call(thisArg, wrap(value), wrap(key), observed);
			});
		}
	};
	extend(instrumentations, readonly ? {
		add: createReadonlyMethod("add"),
		set: createReadonlyMethod("set"),
		delete: createReadonlyMethod("delete"),
		clear: createReadonlyMethod("clear")
	} : {
		add(value) {
			const target = /* @__PURE__ */ toRaw(this);
			const proto = getProto(target);
			const rawValue = /* @__PURE__ */ toRaw(value);
			const valueToAdd = !shallow && !/* @__PURE__ */ isShallow(value) && !/* @__PURE__ */ isReadonly$1(value) ? rawValue : value;
			if (!(proto.has.call(target, valueToAdd) || hasChanged(value, valueToAdd) && proto.has.call(target, value) || hasChanged(rawValue, valueToAdd) && proto.has.call(target, rawValue))) {
				target.add(valueToAdd);
				trigger(target, "add", valueToAdd, valueToAdd);
			}
			return this;
		},
		set(key, value) {
			if (!shallow && !/* @__PURE__ */ isShallow(value) && !/* @__PURE__ */ isReadonly$1(value)) value = /* @__PURE__ */ toRaw(value);
			const target = /* @__PURE__ */ toRaw(this);
			const { has, get } = getProto(target);
			let hadKey = has.call(target, key);
			if (!hadKey) {
				key = /* @__PURE__ */ toRaw(key);
				hadKey = has.call(target, key);
			} else if (!!(process.env.NODE_ENV !== "production")) checkIdentityKeys(target, has, key);
			const oldValue = get.call(target, key);
			target.set(key, value);
			if (!hadKey) trigger(target, "add", key, value);
			else if (hasChanged(value, oldValue)) trigger(target, "set", key, value, oldValue);
			return this;
		},
		delete(key) {
			const target = /* @__PURE__ */ toRaw(this);
			const { has, get } = getProto(target);
			let hadKey = has.call(target, key);
			if (!hadKey) {
				key = /* @__PURE__ */ toRaw(key);
				hadKey = has.call(target, key);
			} else if (!!(process.env.NODE_ENV !== "production")) checkIdentityKeys(target, has, key);
			const oldValue = get ? get.call(target, key) : void 0;
			const result = target.delete(key);
			if (hadKey) trigger(target, "delete", key, void 0, oldValue);
			return result;
		},
		clear() {
			const target = /* @__PURE__ */ toRaw(this);
			const hadItems = target.size !== 0;
			const oldTarget = !!(process.env.NODE_ENV !== "production") ? isMap(target) ? new Map(target) : new Set(target) : void 0;
			const result = target.clear();
			if (hadItems) trigger(target, "clear", void 0, void 0, oldTarget);
			return result;
		}
	});
	[
		"keys",
		"values",
		"entries",
		Symbol.iterator
	].forEach((method) => {
		instrumentations[method] = createIterableMethod(method, readonly, shallow);
	});
	return instrumentations;
}
function createInstrumentationGetter(isReadonly2, shallow) {
	const instrumentations = createInstrumentations(isReadonly2, shallow);
	return (target, key, receiver) => {
		if (key === "__v_isReactive") return !isReadonly2;
		else if (key === "__v_isReadonly") return isReadonly2;
		else if (key === "__v_raw") return target;
		return Reflect.get(hasOwn(instrumentations, key) && key in target ? instrumentations : target, key, receiver);
	};
}
var mutableCollectionHandlers = { get: /* @__PURE__ */ createInstrumentationGetter(false, false) };
var readonlyCollectionHandlers = { get: /* @__PURE__ */ createInstrumentationGetter(true, false) };
var shallowReadonlyCollectionHandlers = { get: /* @__PURE__ */ createInstrumentationGetter(true, true) };
function checkIdentityKeys(target, has, key) {
	const rawKey = /* @__PURE__ */ toRaw(key);
	if (rawKey !== key && has.call(target, rawKey)) {
		const type = toRawType(target);
		warn$2(`Reactive ${type} contains both the raw and reactive versions of the same object${type === `Map` ? ` as keys` : ``}, which can lead to inconsistencies. Avoid differentiating between the raw and reactive versions of an object and only use the reactive version if possible.`);
	}
}
var reactiveMap = /* @__PURE__ */ new WeakMap();
var shallowReactiveMap = /* @__PURE__ */ new WeakMap();
var readonlyMap = /* @__PURE__ */ new WeakMap();
var shallowReadonlyMap = /* @__PURE__ */ new WeakMap();
function targetTypeMap(rawType) {
	switch (rawType) {
		case "Object":
		case "Array": return 1;
		case "Map":
		case "Set":
		case "WeakMap":
		case "WeakSet": return 2;
		default: return 0;
	}
}
function getTargetType(value) {
	return value["__v_skip"] || !Object.isExtensible(value) ? 0 : targetTypeMap(toRawType(value));
}
/* @__NO_SIDE_EFFECTS__ */
function reactive(target) {
	if (/* @__PURE__ */ isReadonly$1(target)) return target;
	return createReactiveObject(target, false, mutableHandlers, mutableCollectionHandlers, reactiveMap);
}
/* @__NO_SIDE_EFFECTS__ */
function readonly(target) {
	return createReactiveObject(target, true, readonlyHandlers, readonlyCollectionHandlers, readonlyMap);
}
/* @__NO_SIDE_EFFECTS__ */
function shallowReadonly(target) {
	return createReactiveObject(target, true, shallowReadonlyHandlers, shallowReadonlyCollectionHandlers, shallowReadonlyMap);
}
function createReactiveObject(target, isReadonly2, baseHandlers, collectionHandlers, proxyMap) {
	if (!isObject(target)) {
		if (!!(process.env.NODE_ENV !== "production")) warn$2(`value cannot be made ${isReadonly2 ? "readonly" : "reactive"}: ${String(target)}`);
		return target;
	}
	if (target["__v_raw"] && !(isReadonly2 && target["__v_isReactive"])) return target;
	const targetType = getTargetType(target);
	if (targetType === 0) return target;
	const existingProxy = proxyMap.get(target);
	if (existingProxy) return existingProxy;
	const proxy = new Proxy(target, targetType === 2 ? collectionHandlers : baseHandlers);
	proxyMap.set(target, proxy);
	return proxy;
}
/* @__NO_SIDE_EFFECTS__ */
function isReactive(value) {
	if (/* @__PURE__ */ isReadonly$1(value)) return /* @__PURE__ */ isReactive(value["__v_raw"]);
	return !!(value && value["__v_isReactive"]);
}
/* @__NO_SIDE_EFFECTS__ */
function isReadonly$1(value) {
	return !!(value && value["__v_isReadonly"]);
}
/* @__NO_SIDE_EFFECTS__ */
function isShallow(value) {
	return !!(value && value["__v_isShallow"]);
}
/* @__NO_SIDE_EFFECTS__ */
function isProxy(value) {
	return value ? !!value["__v_raw"] : false;
}
/* @__NO_SIDE_EFFECTS__ */
function toRaw(observed) {
	const raw = observed && observed["__v_raw"];
	return raw ? /* @__PURE__ */ toRaw(raw) : observed;
}
function markRaw(value) {
	if (!hasOwn(value, "__v_skip") && Object.isExtensible(value)) def(value, "__v_skip", true);
	return value;
}
var toReactive = (value) => isObject(value) ? /* @__PURE__ */ reactive(value) : value;
var toReadonly = (value) => isObject(value) ? /* @__PURE__ */ readonly(value) : value;
/* @__NO_SIDE_EFFECTS__ */
function isRef(r) {
	return r ? r["__v_isRef"] === true : false;
}
/* @__NO_SIDE_EFFECTS__ */
function ref(value) {
	return createRef(value, false);
}
/* @__NO_SIDE_EFFECTS__ */
function shallowRef(value) {
	return createRef(value, true);
}
function createRef(rawValue, shallow) {
	if (/* @__PURE__ */ isRef(rawValue)) return rawValue;
	return new RefImpl(rawValue, shallow);
}
var RefImpl = class {
	constructor(value, isShallow2) {
		this.dep = new Dep();
		this["__v_isRef"] = true;
		this["__v_isShallow"] = false;
		this._rawValue = isShallow2 ? value : /* @__PURE__ */ toRaw(value);
		this._value = isShallow2 ? value : toReactive(value);
		this["__v_isShallow"] = isShallow2;
	}
	get value() {
		if (!!(process.env.NODE_ENV !== "production")) this.dep.track({
			target: this,
			type: "get",
			key: "value"
		});
		else this.dep.track();
		return this._value;
	}
	set value(newValue) {
		const oldValue = this._rawValue;
		const useDirectValue = this["__v_isShallow"] || /* @__PURE__ */ isShallow(newValue) || /* @__PURE__ */ isReadonly$1(newValue);
		newValue = useDirectValue ? newValue : /* @__PURE__ */ toRaw(newValue);
		if (hasChanged(newValue, oldValue)) {
			this._rawValue = newValue;
			this._value = useDirectValue ? newValue : toReactive(newValue);
			if (!!(process.env.NODE_ENV !== "production")) this.dep.trigger({
				target: this,
				type: "set",
				key: "value",
				newValue,
				oldValue
			});
			else this.dep.trigger();
		}
	}
};
function triggerRef(ref2) {
	if (ref2.dep) if (!!(process.env.NODE_ENV !== "production")) ref2.dep.trigger({
		target: ref2,
		type: "set",
		key: "value",
		newValue: ref2._value
	});
	else ref2.dep.trigger();
}
function unref(ref2) {
	return /* @__PURE__ */ isRef(ref2) ? ref2.value : ref2;
}
var shallowUnwrapHandlers = {
	get: (target, key, receiver) => key === "__v_raw" ? target : unref(Reflect.get(target, key, receiver)),
	set: (target, key, value, receiver) => {
		const oldValue = target[key];
		if (/* @__PURE__ */ isRef(oldValue) && !/* @__PURE__ */ isRef(value)) {
			oldValue.value = value;
			return true;
		} else return Reflect.set(target, key, value, receiver);
	}
};
function proxyRefs(objectWithRefs) {
	return /* @__PURE__ */ isReactive(objectWithRefs) ? objectWithRefs : new Proxy(objectWithRefs, shallowUnwrapHandlers);
}
/* @__NO_SIDE_EFFECTS__ */
function toRefs(object) {
	if (!!(process.env.NODE_ENV !== "production") && !/* @__PURE__ */ isProxy(object)) warn$2(`toRefs() expects a reactive object but received a plain one.`);
	const ret = isArray(object) ? new Array(object.length) : {};
	for (const key in object) ret[key] = propertyToRef(object, key);
	return ret;
}
var ObjectRefImpl = class {
	constructor(_object, key, _defaultValue) {
		this._object = _object;
		this._defaultValue = _defaultValue;
		this["__v_isRef"] = true;
		this._value = void 0;
		this._key = isSymbol(key) ? key : String(key);
		this._raw = /* @__PURE__ */ toRaw(_object);
		let shallow = true;
		let obj = _object;
		if (!isArray(_object) || isSymbol(this._key) || !isIntegerKey(this._key)) do
			shallow = !/* @__PURE__ */ isProxy(obj) || /* @__PURE__ */ isShallow(obj);
		while (shallow && (obj = obj["__v_raw"]));
		this._shallow = shallow;
	}
	get value() {
		let val = this._object[this._key];
		if (this._shallow) val = unref(val);
		return this._value = val === void 0 ? this._defaultValue : val;
	}
	set value(newVal) {
		if (this._shallow && /* @__PURE__ */ isRef(this._raw[this._key])) {
			const nestedRef = this._object[this._key];
			if (/* @__PURE__ */ isRef(nestedRef)) {
				nestedRef.value = newVal;
				return;
			}
		}
		this._object[this._key] = newVal;
	}
	get dep() {
		return getDepFromReactive(this._raw, this._key);
	}
};
var GetterRefImpl = class {
	constructor(_getter) {
		this._getter = _getter;
		this["__v_isRef"] = true;
		this["__v_isReadonly"] = true;
		this._value = void 0;
	}
	get value() {
		return this._value = this._getter();
	}
};
/* @__NO_SIDE_EFFECTS__ */
function toRef(source, key, defaultValue) {
	if (/* @__PURE__ */ isRef(source)) return source;
	else if (isFunction(source)) return new GetterRefImpl(source);
	else if (isObject(source) && arguments.length > 1) return propertyToRef(source, key, defaultValue);
	else return /* @__PURE__ */ ref(source);
}
function propertyToRef(source, key, defaultValue) {
	return new ObjectRefImpl(source, key, defaultValue);
}
var ComputedRefImpl = class {
	constructor(fn, setter, isSSR) {
		this.fn = fn;
		this.setter = setter;
		/**
		* @internal
		*/
		this._value = void 0;
		/**
		* @internal
		*/
		this.dep = new Dep(this);
		/**
		* @internal
		*/
		this.__v_isRef = true;
		/**
		* @internal
		*/
		this.deps = void 0;
		/**
		* @internal
		*/
		this.depsTail = void 0;
		/**
		* @internal
		*/
		this.flags = 16;
		/**
		* @internal
		*/
		this.globalVersion = globalVersion - 1;
		/**
		* @internal
		*/
		this.next = void 0;
		this.effect = this;
		this["__v_isReadonly"] = !setter;
		this.isSSR = isSSR;
	}
	/**
	* @internal
	*/
	notify() {
		this.flags |= 16;
		if (!(this.flags & 8) && activeSub !== this) {
			batch(this, true);
			return true;
		} else if (!!(process.env.NODE_ENV !== "production"));
	}
	get value() {
		const link = !!(process.env.NODE_ENV !== "production") ? this.dep.track({
			target: this,
			type: "get",
			key: "value"
		}) : this.dep.track();
		refreshComputed(this);
		if (link) link.version = this.dep.version;
		return this._value;
	}
	set value(newValue) {
		if (this.setter) this.setter(newValue);
		else if (!!(process.env.NODE_ENV !== "production")) warn$2("Write operation failed: computed value is readonly");
	}
};
/* @__NO_SIDE_EFFECTS__ */
function computed$1(getterOrOptions, debugOptions, isSSR = false) {
	let getter;
	let setter;
	if (isFunction(getterOrOptions)) getter = getterOrOptions;
	else {
		getter = getterOrOptions.get;
		setter = getterOrOptions.set;
	}
	const cRef = new ComputedRefImpl(getter, setter, isSSR);
	if (!!(process.env.NODE_ENV !== "production") && debugOptions && !isSSR) {
		cRef.onTrack = debugOptions.onTrack;
		cRef.onTrigger = debugOptions.onTrigger;
	}
	return cRef;
}
var INITIAL_WATCHER_VALUE = {};
var cleanupMap = /* @__PURE__ */ new WeakMap();
var activeWatcher = void 0;
function onWatcherCleanup(cleanupFn, failSilently = false, owner = activeWatcher) {
	if (owner) {
		let cleanups = cleanupMap.get(owner);
		if (!cleanups) cleanupMap.set(owner, cleanups = []);
		cleanups.push(cleanupFn);
	} else if (!!(process.env.NODE_ENV !== "production") && !failSilently) warn$2(`onWatcherCleanup() was called when there was no active watcher to associate with.`);
}
function watch$1(source, cb, options = EMPTY_OBJ) {
	const { immediate, deep, once, scheduler, augmentJob, call } = options;
	const warnInvalidSource = (s) => {
		(options.onWarn || warn$2)(`Invalid watch source: `, s, `A watch source can only be a getter/effect function, a ref, a reactive object, or an array of these types.`);
	};
	const reactiveGetter = (source2) => {
		if (deep) return source2;
		if (/* @__PURE__ */ isShallow(source2) || deep === false || deep === 0) return traverse(source2, 1);
		return traverse(source2);
	};
	let effect;
	let getter;
	let cleanup;
	let boundCleanup;
	let forceTrigger = false;
	let isMultiSource = false;
	if (/* @__PURE__ */ isRef(source)) {
		getter = () => source.value;
		forceTrigger = /* @__PURE__ */ isShallow(source);
	} else if (/* @__PURE__ */ isReactive(source)) {
		getter = () => reactiveGetter(source);
		forceTrigger = true;
	} else if (isArray(source)) {
		isMultiSource = true;
		forceTrigger = source.some((s) => /* @__PURE__ */ isReactive(s) || /* @__PURE__ */ isShallow(s));
		getter = () => source.map((s) => {
			if (/* @__PURE__ */ isRef(s)) return s.value;
			else if (/* @__PURE__ */ isReactive(s)) return reactiveGetter(s);
			else if (isFunction(s)) return call ? call(s, 2) : s();
			else process.env.NODE_ENV !== "production" && warnInvalidSource(s);
		});
	} else if (isFunction(source)) if (cb) getter = call ? () => call(source, 2) : source;
	else getter = () => {
		if (cleanup) {
			pauseTracking();
			try {
				cleanup();
			} finally {
				resetTracking();
			}
		}
		const currentEffect = activeWatcher;
		activeWatcher = effect;
		try {
			return call ? call(source, 3, [boundCleanup]) : source(boundCleanup);
		} finally {
			activeWatcher = currentEffect;
		}
	};
	else {
		getter = NOOP;
		process.env.NODE_ENV !== "production" && warnInvalidSource(source);
	}
	if (cb && deep) {
		const baseGetter = getter;
		const depth = deep === true ? Infinity : deep;
		getter = () => traverse(baseGetter(), depth);
	}
	const scope = getCurrentScope();
	const watchHandle = () => {
		effect.stop();
		if (scope && scope.active) remove(scope.effects, effect);
	};
	if (once && cb) {
		const _cb = cb;
		cb = (...args) => {
			_cb(...args);
			watchHandle();
		};
	}
	let oldValue = isMultiSource ? new Array(source.length).fill(INITIAL_WATCHER_VALUE) : INITIAL_WATCHER_VALUE;
	const job = (immediateFirstRun) => {
		if (!(effect.flags & 1) || !effect.dirty && !immediateFirstRun) return;
		if (cb) {
			const newValue = effect.run();
			if (deep || forceTrigger || (isMultiSource ? newValue.some((v, i) => hasChanged(v, oldValue[i])) : hasChanged(newValue, oldValue))) {
				if (cleanup) cleanup();
				const currentWatcher = activeWatcher;
				activeWatcher = effect;
				try {
					const args = [
						newValue,
						oldValue === INITIAL_WATCHER_VALUE ? void 0 : isMultiSource && oldValue[0] === INITIAL_WATCHER_VALUE ? [] : oldValue,
						boundCleanup
					];
					oldValue = newValue;
					call ? call(cb, 3, args) : cb(...args);
				} finally {
					activeWatcher = currentWatcher;
				}
			}
		} else effect.run();
	};
	if (augmentJob) augmentJob(job);
	effect = new ReactiveEffect(getter);
	effect.scheduler = scheduler ? () => scheduler(job, false) : job;
	boundCleanup = (fn) => onWatcherCleanup(fn, false, effect);
	cleanup = effect.onStop = () => {
		const cleanups = cleanupMap.get(effect);
		if (cleanups) {
			if (call) call(cleanups, 4);
			else for (const cleanup2 of cleanups) cleanup2();
			cleanupMap.delete(effect);
		}
	};
	if (!!(process.env.NODE_ENV !== "production")) {
		effect.onTrack = options.onTrack;
		effect.onTrigger = options.onTrigger;
	}
	if (cb) if (immediate) job(true);
	else oldValue = effect.run();
	else if (scheduler) scheduler(job.bind(null, true), true);
	else effect.run();
	watchHandle.pause = effect.pause.bind(effect);
	watchHandle.resume = effect.resume.bind(effect);
	watchHandle.stop = watchHandle;
	return watchHandle;
}
function traverse(value, depth = Infinity, seen) {
	if (depth <= 0 || !isObject(value) || value["__v_skip"]) return value;
	seen = seen || /* @__PURE__ */ new Map();
	if ((seen.get(value) || 0) >= depth) return value;
	seen.set(value, depth);
	depth--;
	if (/* @__PURE__ */ isRef(value)) traverse(value.value, depth, seen);
	else if (isArray(value)) for (let i = 0; i < value.length; i++) traverse(value[i], depth, seen);
	else if (isSet(value) || isMap(value)) value.forEach((v) => {
		traverse(v, depth, seen);
	});
	else if (isPlainObject$1(value)) {
		for (const key in value) traverse(value[key], depth, seen);
		for (const key of Object.getOwnPropertySymbols(value)) if (Object.prototype.propertyIsEnumerable.call(value, key)) traverse(value[key], depth, seen);
	}
	return value;
}
//#endregion
//#region node_modules/@vue/runtime-core/dist/runtime-core.esm-bundler.js
/**
* @vue/runtime-core v3.5.34
* (c) 2018-present Yuxi (Evan) You and Vue contributors
* @license MIT
**/
var stack = [];
function pushWarningContext(vnode) {
	stack.push(vnode);
}
function popWarningContext() {
	stack.pop();
}
var isWarning = false;
function warn$1(msg, ...args) {
	if (isWarning) return;
	isWarning = true;
	pauseTracking();
	const instance = stack.length ? stack[stack.length - 1].component : null;
	const appWarnHandler = instance && instance.appContext.config.warnHandler;
	const trace = getComponentTrace();
	if (appWarnHandler) callWithErrorHandling(appWarnHandler, instance, 11, [
		msg + args.map((a) => {
			var _a, _b;
			return (_b = (_a = a.toString) == null ? void 0 : _a.call(a)) != null ? _b : JSON.stringify(a);
		}).join(""),
		instance && instance.proxy,
		trace.map(({ vnode }) => `at <${formatComponentName(instance, vnode.type)}>`).join("\n"),
		trace
	]);
	else {
		const warnArgs = [`[Vue warn]: ${msg}`, ...args];
		if (trace.length && true) warnArgs.push(`
`, ...formatTrace(trace));
		console.warn(...warnArgs);
	}
	resetTracking();
	isWarning = false;
}
function getComponentTrace() {
	let currentVNode = stack[stack.length - 1];
	if (!currentVNode) return [];
	const normalizedStack = [];
	while (currentVNode) {
		const last = normalizedStack[0];
		if (last && last.vnode === currentVNode) last.recurseCount++;
		else normalizedStack.push({
			vnode: currentVNode,
			recurseCount: 0
		});
		const parentInstance = currentVNode.component && currentVNode.component.parent;
		currentVNode = parentInstance && parentInstance.vnode;
	}
	return normalizedStack;
}
function formatTrace(trace) {
	const logs = [];
	trace.forEach((entry, i) => {
		logs.push(...i === 0 ? [] : [`
`], ...formatTraceEntry(entry));
	});
	return logs;
}
function formatTraceEntry({ vnode, recurseCount }) {
	const postfix = recurseCount > 0 ? `... (${recurseCount} recursive calls)` : ``;
	const isRoot = vnode.component ? vnode.component.parent == null : false;
	const open = ` at <${formatComponentName(vnode.component, vnode.type, isRoot)}`;
	const close = `>` + postfix;
	return vnode.props ? [
		open,
		...formatProps(vnode.props),
		close
	] : [open + close];
}
function formatProps(props) {
	const res = [];
	const keys = Object.keys(props);
	keys.slice(0, 3).forEach((key) => {
		res.push(...formatProp(key, props[key]));
	});
	if (keys.length > 3) res.push(` ...`);
	return res;
}
function formatProp(key, value, raw) {
	if (isString(value)) {
		value = JSON.stringify(value);
		return raw ? value : [`${key}=${value}`];
	} else if (typeof value === "number" || typeof value === "boolean" || value == null) return raw ? value : [`${key}=${value}`];
	else if (/* @__PURE__ */ isRef(value)) {
		value = formatProp(key, /* @__PURE__ */ toRaw(value.value), true);
		return raw ? value : [
			`${key}=Ref<`,
			value,
			`>`
		];
	} else if (isFunction(value)) return [`${key}=fn${value.name ? `<${value.name}>` : ``}`];
	else {
		value = /* @__PURE__ */ toRaw(value);
		return raw ? value : [`${key}=`, value];
	}
}
var ErrorTypeStrings$1 = {
	["sp"]: "serverPrefetch hook",
	["bc"]: "beforeCreate hook",
	["c"]: "created hook",
	["bm"]: "beforeMount hook",
	["m"]: "mounted hook",
	["bu"]: "beforeUpdate hook",
	["u"]: "updated",
	["bum"]: "beforeUnmount hook",
	["um"]: "unmounted hook",
	["a"]: "activated hook",
	["da"]: "deactivated hook",
	["ec"]: "errorCaptured hook",
	["rtc"]: "renderTracked hook",
	["rtg"]: "renderTriggered hook",
	[0]: "setup function",
	[1]: "render function",
	[2]: "watcher getter",
	[3]: "watcher callback",
	[4]: "watcher cleanup function",
	[5]: "native event handler",
	[6]: "component event handler",
	[7]: "vnode hook",
	[8]: "directive hook",
	[9]: "transition hook",
	[10]: "app errorHandler",
	[11]: "app warnHandler",
	[12]: "ref function",
	[13]: "async component loader",
	[14]: "scheduler flush",
	[15]: "component update",
	[16]: "app unmount cleanup function"
};
function callWithErrorHandling(fn, instance, type, args) {
	try {
		return args ? fn(...args) : fn();
	} catch (err) {
		handleError(err, instance, type);
	}
}
function callWithAsyncErrorHandling(fn, instance, type, args) {
	if (isFunction(fn)) {
		const res = callWithErrorHandling(fn, instance, type, args);
		if (res && isPromise(res)) res.catch((err) => {
			handleError(err, instance, type);
		});
		return res;
	}
	if (isArray(fn)) {
		const values = [];
		for (let i = 0; i < fn.length; i++) values.push(callWithAsyncErrorHandling(fn[i], instance, type, args));
		return values;
	} else if (!!(process.env.NODE_ENV !== "production")) warn$1(`Invalid value type passed to callWithAsyncErrorHandling(): ${typeof fn}`);
}
function handleError(err, instance, type, throwInDev = true) {
	const contextVNode = instance ? instance.vnode : null;
	const { errorHandler, throwUnhandledErrorInProduction } = instance && instance.appContext.config || EMPTY_OBJ;
	if (instance) {
		let cur = instance.parent;
		const exposedInstance = instance.proxy;
		const errorInfo = !!(process.env.NODE_ENV !== "production") ? ErrorTypeStrings$1[type] : `https://vuejs.org/error-reference/#runtime-${type}`;
		while (cur) {
			const errorCapturedHooks = cur.ec;
			if (errorCapturedHooks) {
				for (let i = 0; i < errorCapturedHooks.length; i++) if (errorCapturedHooks[i](err, exposedInstance, errorInfo) === false) return;
			}
			cur = cur.parent;
		}
		if (errorHandler) {
			pauseTracking();
			callWithErrorHandling(errorHandler, null, 10, [
				err,
				exposedInstance,
				errorInfo
			]);
			resetTracking();
			return;
		}
	}
	logError(err, type, contextVNode, throwInDev, throwUnhandledErrorInProduction);
}
function logError(err, type, contextVNode, throwInDev = true, throwInProd = false) {
	if (!!(process.env.NODE_ENV !== "production")) {
		const info = ErrorTypeStrings$1[type];
		if (contextVNode) pushWarningContext(contextVNode);
		warn$1(`Unhandled error${info ? ` during execution of ${info}` : ``}`);
		if (contextVNode) popWarningContext();
		if (throwInDev) throw err;
		else console.error(err);
	} else if (throwInProd) throw err;
	else console.error(err);
}
var queue = [];
var flushIndex = -1;
var pendingPostFlushCbs = [];
var activePostFlushCbs = null;
var postFlushIndex = 0;
var resolvedPromise = /* @__PURE__ */ Promise.resolve();
var currentFlushPromise = null;
var RECURSION_LIMIT = 100;
function nextTick(fn) {
	const p = currentFlushPromise || resolvedPromise;
	return fn ? p.then(this ? fn.bind(this) : fn) : p;
}
function findInsertionIndex(id) {
	let start = flushIndex + 1;
	let end = queue.length;
	while (start < end) {
		const middle = start + end >>> 1;
		const middleJob = queue[middle];
		const middleJobId = getId(middleJob);
		if (middleJobId < id || middleJobId === id && middleJob.flags & 2) start = middle + 1;
		else end = middle;
	}
	return start;
}
function queueJob(job) {
	if (!(job.flags & 1)) {
		const jobId = getId(job);
		const lastJob = queue[queue.length - 1];
		if (!lastJob || !(job.flags & 2) && jobId >= getId(lastJob)) queue.push(job);
		else queue.splice(findInsertionIndex(jobId), 0, job);
		job.flags |= 1;
		queueFlush();
	}
}
function queueFlush() {
	if (!currentFlushPromise) currentFlushPromise = resolvedPromise.then(flushJobs);
}
function queuePostFlushCb(cb) {
	if (!isArray(cb)) {
		if (activePostFlushCbs && cb.id === -1) activePostFlushCbs.splice(postFlushIndex + 1, 0, cb);
		else if (!(cb.flags & 1)) {
			pendingPostFlushCbs.push(cb);
			cb.flags |= 1;
		}
	} else pendingPostFlushCbs.push(...cb);
	queueFlush();
}
function flushPostFlushCbs(seen) {
	if (pendingPostFlushCbs.length) {
		const deduped = [...new Set(pendingPostFlushCbs)].sort((a, b) => getId(a) - getId(b));
		pendingPostFlushCbs.length = 0;
		if (activePostFlushCbs) {
			activePostFlushCbs.push(...deduped);
			return;
		}
		activePostFlushCbs = deduped;
		if (!!(process.env.NODE_ENV !== "production")) seen = seen || /* @__PURE__ */ new Map();
		for (postFlushIndex = 0; postFlushIndex < activePostFlushCbs.length; postFlushIndex++) {
			const cb = activePostFlushCbs[postFlushIndex];
			if (!!(process.env.NODE_ENV !== "production") && checkRecursiveUpdates(seen, cb)) continue;
			if (cb.flags & 4) cb.flags &= -2;
			if (!(cb.flags & 8)) cb();
			cb.flags &= -2;
		}
		activePostFlushCbs = null;
		postFlushIndex = 0;
	}
}
var getId = (job) => job.id == null ? job.flags & 2 ? -1 : Infinity : job.id;
function flushJobs(seen) {
	if (!!(process.env.NODE_ENV !== "production")) seen = seen || /* @__PURE__ */ new Map();
	const check = !!(process.env.NODE_ENV !== "production") ? (job) => checkRecursiveUpdates(seen, job) : NOOP;
	try {
		for (flushIndex = 0; flushIndex < queue.length; flushIndex++) {
			const job = queue[flushIndex];
			if (job && !(job.flags & 8)) {
				if (!!(process.env.NODE_ENV !== "production") && check(job)) continue;
				if (job.flags & 4) job.flags &= -2;
				callWithErrorHandling(job, job.i, job.i ? 15 : 14);
				if (!(job.flags & 4)) job.flags &= -2;
			}
		}
	} finally {
		for (; flushIndex < queue.length; flushIndex++) {
			const job = queue[flushIndex];
			if (job) job.flags &= -2;
		}
		flushIndex = -1;
		queue.length = 0;
		flushPostFlushCbs(seen);
		currentFlushPromise = null;
		if (queue.length || pendingPostFlushCbs.length) flushJobs(seen);
	}
}
function checkRecursiveUpdates(seen, fn) {
	const count = seen.get(fn) || 0;
	if (count > RECURSION_LIMIT) {
		const instance = fn.i;
		const componentName = instance && getComponentName(instance.type);
		handleError(`Maximum recursive updates exceeded${componentName ? ` in component <${componentName}>` : ``}. This means you have a reactive effect that is mutating its own dependencies and thus recursively triggering itself. Possible sources include component template, render function, updated hook or watcher source function.`, null, 10);
		return true;
	}
	seen.set(fn, count + 1);
	return false;
}
var hmrDirtyComponents = /* @__PURE__ */ new Map();
if (!!(process.env.NODE_ENV !== "production")) getGlobalThis().__VUE_HMR_RUNTIME__ = {
	createRecord: tryWrap(createRecord),
	rerender: tryWrap(rerender),
	reload: tryWrap(reload)
};
var map = /* @__PURE__ */ new Map();
function createRecord(id, initialDef) {
	if (map.has(id)) return false;
	map.set(id, {
		initialDef: normalizeClassComponent(initialDef),
		instances: /* @__PURE__ */ new Set()
	});
	return true;
}
function normalizeClassComponent(component) {
	return isClassComponent(component) ? component.__vccOpts : component;
}
function rerender(id, newRender) {
	const record = map.get(id);
	if (!record) return;
	record.initialDef.render = newRender;
	[...record.instances].forEach((instance) => {
		if (newRender) {
			instance.render = newRender;
			normalizeClassComponent(instance.type).render = newRender;
		}
		instance.renderCache = [];
		if (!(instance.job.flags & 8)) instance.update();
	});
}
function reload(id, newComp) {
	const record = map.get(id);
	if (!record) return;
	newComp = normalizeClassComponent(newComp);
	updateComponentDef(record.initialDef, newComp);
	const instances = [...record.instances];
	for (let i = 0; i < instances.length; i++) {
		const instance = instances[i];
		const oldComp = normalizeClassComponent(instance.type);
		let dirtyInstances = hmrDirtyComponents.get(oldComp);
		if (!dirtyInstances) {
			if (oldComp !== record.initialDef) updateComponentDef(oldComp, newComp);
			hmrDirtyComponents.set(oldComp, dirtyInstances = /* @__PURE__ */ new Set());
		}
		dirtyInstances.add(instance);
		instance.appContext.propsCache.delete(instance.type);
		instance.appContext.emitsCache.delete(instance.type);
		instance.appContext.optionsCache.delete(instance.type);
		if (instance.ceReload) {
			dirtyInstances.add(instance);
			instance.ceReload(newComp.styles);
			dirtyInstances.delete(instance);
		} else if (instance.parent) queueJob(() => {
			if (!(instance.job.flags & 8)) {
				instance.parent.update();
				dirtyInstances.delete(instance);
			}
		});
		else if (instance.appContext.reload) instance.appContext.reload();
		else if (typeof window !== "undefined") window.location.reload();
		else console.warn("[HMR] Root or manually mounted instance modified. Full reload required.");
		if (instance.root.ce && instance !== instance.root) instance.root.ce._removeChildStyle(oldComp);
	}
	queuePostFlushCb(() => {
		hmrDirtyComponents.clear();
	});
}
function updateComponentDef(oldComp, newComp) {
	extend(oldComp, newComp);
	for (const key in oldComp) if (key !== "__file" && !(key in newComp)) delete oldComp[key];
}
function tryWrap(fn) {
	return (id, arg) => {
		try {
			return fn(id, arg);
		} catch (e) {
			console.error(e);
			console.warn(`[HMR] Something went wrong during Vue component hot-reload. Full reload required.`);
		}
	};
}
var devtools$1;
var buffer = [];
function setDevtoolsHook$1(hook, target) {
	var _a, _b;
	devtools$1 = hook;
	if (devtools$1) {
		devtools$1.enabled = true;
		buffer.forEach(({ event, args }) => devtools$1.emit(event, ...args));
		buffer = [];
	} else if (typeof window !== "undefined" && window.HTMLElement && !((_b = (_a = window.navigator) == null ? void 0 : _a.userAgent) == null ? void 0 : _b.includes("jsdom"))) {
		(target.__VUE_DEVTOOLS_HOOK_REPLAY__ = target.__VUE_DEVTOOLS_HOOK_REPLAY__ || []).push((newHook) => {
			setDevtoolsHook$1(newHook, target);
		});
		setTimeout(() => {
			if (!devtools$1) {
				target.__VUE_DEVTOOLS_HOOK_REPLAY__ = null;
				buffer = [];
			}
		}, 3e3);
	} else buffer = [];
}
var currentRenderingInstance = null;
var currentScopeId = null;
function inject(key, defaultValue, treatDefaultAsFactory = false) {
	const instance = getCurrentInstance();
	if (instance || currentApp) {
		let provides = currentApp ? currentApp._context.provides : instance ? instance.parent == null || instance.ce ? instance.vnode.appContext && instance.vnode.appContext.provides : instance.parent.provides : void 0;
		if (provides && key in provides) return provides[key];
		else if (arguments.length > 1) return treatDefaultAsFactory && isFunction(defaultValue) ? defaultValue.call(instance && instance.proxy) : defaultValue;
		else if (!!(process.env.NODE_ENV !== "production")) warn$1(`injection "${String(key)}" not found.`);
	} else if (!!(process.env.NODE_ENV !== "production")) warn$1(`inject() can only be used inside setup() or functional components.`);
}
function hasInjectionContext() {
	return !!(getCurrentInstance() || currentApp);
}
var ssrContextKey = /* @__PURE__ */ Symbol.for("v-scx");
var useSSRContext = () => {
	{
		const ctx = inject(ssrContextKey);
		if (!ctx) process.env.NODE_ENV !== "production" && warn$1(`Server rendering context not provided. Make sure to only call useSSRContext() conditionally in the server build.`);
		return ctx;
	}
};
function watch(source, cb, options) {
	if (!!(process.env.NODE_ENV !== "production") && !isFunction(cb)) warn$1(`\`watch(fn, options?)\` signature has been moved to a separate API. Use \`watchEffect(fn, options?)\` instead. \`watch\` now only supports \`watch(source, cb, options?) signature.`);
	return doWatch(source, cb, options);
}
function doWatch(source, cb, options = EMPTY_OBJ) {
	const { immediate, deep, flush, once } = options;
	if (!!(process.env.NODE_ENV !== "production") && !cb) {
		if (immediate !== void 0) warn$1(`watch() "immediate" option is only respected when using the watch(source, callback, options?) signature.`);
		if (deep !== void 0) warn$1(`watch() "deep" option is only respected when using the watch(source, callback, options?) signature.`);
		if (once !== void 0) warn$1(`watch() "once" option is only respected when using the watch(source, callback, options?) signature.`);
	}
	const baseWatchOptions = extend({}, options);
	if (!!(process.env.NODE_ENV !== "production")) baseWatchOptions.onWarn = warn$1;
	const runsImmediately = cb && immediate || !cb && flush !== "post";
	let ssrCleanup;
	if (isInSSRComponentSetup) {
		if (flush === "sync") {
			const ctx = useSSRContext();
			ssrCleanup = ctx.__watcherHandles || (ctx.__watcherHandles = []);
		} else if (!runsImmediately) {
			const watchStopHandle = () => {};
			watchStopHandle.stop = NOOP;
			watchStopHandle.resume = NOOP;
			watchStopHandle.pause = NOOP;
			return watchStopHandle;
		}
	}
	const instance = currentInstance;
	baseWatchOptions.call = (fn, type, args) => callWithAsyncErrorHandling(fn, instance, type, args);
	let isPre = false;
	if (flush === "post") baseWatchOptions.scheduler = (job) => {
		queuePostRenderEffect(job, instance && instance.suspense);
	};
	else if (flush !== "sync") {
		isPre = true;
		baseWatchOptions.scheduler = (job, isFirstRun) => {
			if (isFirstRun) job();
			else queueJob(job);
		};
	}
	baseWatchOptions.augmentJob = (job) => {
		if (cb) job.flags |= 4;
		if (isPre) {
			job.flags |= 2;
			if (instance) {
				job.id = instance.uid;
				job.i = instance;
			}
		}
	};
	const watchHandle = watch$1(source, cb, baseWatchOptions);
	if (isInSSRComponentSetup) {
		if (ssrCleanup) ssrCleanup.push(watchHandle);
		else if (runsImmediately) watchHandle();
	}
	return watchHandle;
}
function instanceWatch(source, value, options) {
	const publicThis = this.proxy;
	const getter = isString(source) ? source.includes(".") ? createPathGetter(publicThis, source) : () => publicThis[source] : source.bind(publicThis, publicThis);
	let cb;
	if (isFunction(value)) cb = value;
	else {
		cb = value.handler;
		options = value;
	}
	const reset = setCurrentInstance(this);
	const res = doWatch(getter, cb.bind(publicThis), options);
	reset();
	return res;
}
function createPathGetter(ctx, path) {
	const segments = path.split(".");
	return () => {
		let cur = ctx;
		for (let i = 0; i < segments.length && cur; i++) cur = cur[segments[i]];
		return cur;
	};
}
var isTeleport = (type) => type.__isTeleport;
function setTransitionHooks(vnode, hooks) {
	if (vnode.shapeFlag & 6 && vnode.component) {
		vnode.transition = hooks;
		setTransitionHooks(vnode.component.subTree, hooks);
	} else if (vnode.shapeFlag & 128) {
		vnode.ssContent.transition = hooks.clone(vnode.ssContent);
		vnode.ssFallback.transition = hooks.clone(vnode.ssFallback);
	} else vnode.transition = hooks;
}
getGlobalThis().requestIdleCallback;
getGlobalThis().cancelIdleCallback;
var NULL_DYNAMIC_COMPONENT = /* @__PURE__ */ Symbol.for("v-ndc");
var getPublicInstance = (i) => {
	if (!i) return null;
	if (isStatefulComponent(i)) return getComponentPublicInstance(i);
	return getPublicInstance(i.parent);
};
var publicPropertiesMap = /* @__PURE__ */ extend(/* @__PURE__ */ Object.create(null), {
	$: (i) => i,
	$el: (i) => i.vnode.el,
	$data: (i) => i.data,
	$props: (i) => !!(process.env.NODE_ENV !== "production") ? /* @__PURE__ */ shallowReadonly(i.props) : i.props,
	$attrs: (i) => !!(process.env.NODE_ENV !== "production") ? /* @__PURE__ */ shallowReadonly(i.attrs) : i.attrs,
	$slots: (i) => !!(process.env.NODE_ENV !== "production") ? /* @__PURE__ */ shallowReadonly(i.slots) : i.slots,
	$refs: (i) => !!(process.env.NODE_ENV !== "production") ? /* @__PURE__ */ shallowReadonly(i.refs) : i.refs,
	$parent: (i) => getPublicInstance(i.parent),
	$root: (i) => getPublicInstance(i.root),
	$host: (i) => i.ce,
	$emit: (i) => i.emit,
	$options: (i) => __VUE_OPTIONS_API__ ? resolveMergedOptions(i) : i.type,
	$forceUpdate: (i) => i.f || (i.f = () => {
		queueJob(i.update);
	}),
	$nextTick: (i) => i.n || (i.n = nextTick.bind(i.proxy)),
	$watch: (i) => __VUE_OPTIONS_API__ ? instanceWatch.bind(i) : NOOP
});
var isReservedPrefix = (key) => key === "_" || key === "$";
var hasSetupBinding = (state, key) => state !== EMPTY_OBJ && !state.__isScriptSetup && hasOwn(state, key);
var PublicInstanceProxyHandlers = {
	get({ _: instance }, key) {
		if (key === "__v_skip") return true;
		const { ctx, setupState, data, props, accessCache, type, appContext } = instance;
		if (!!(process.env.NODE_ENV !== "production") && key === "__isVue") return true;
		if (key[0] !== "$") {
			const n = accessCache[key];
			if (n !== void 0) switch (n) {
				case 1: return setupState[key];
				case 2: return data[key];
				case 4: return ctx[key];
				case 3: return props[key];
			}
			else if (hasSetupBinding(setupState, key)) {
				accessCache[key] = 1;
				return setupState[key];
			} else if (__VUE_OPTIONS_API__ && data !== EMPTY_OBJ && hasOwn(data, key)) {
				accessCache[key] = 2;
				return data[key];
			} else if (hasOwn(props, key)) {
				accessCache[key] = 3;
				return props[key];
			} else if (ctx !== EMPTY_OBJ && hasOwn(ctx, key)) {
				accessCache[key] = 4;
				return ctx[key];
			} else if (!__VUE_OPTIONS_API__ || shouldCacheAccess) accessCache[key] = 0;
		}
		const publicGetter = publicPropertiesMap[key];
		let cssModule, globalProperties;
		if (publicGetter) {
			if (key === "$attrs") {
				track(instance.attrs, "get", "");
				process.env.NODE_ENV;
			} else if (!!(process.env.NODE_ENV !== "production") && key === "$slots") track(instance, "get", key);
			return publicGetter(instance);
		} else if ((cssModule = type.__cssModules) && (cssModule = cssModule[key])) return cssModule;
		else if (ctx !== EMPTY_OBJ && hasOwn(ctx, key)) {
			accessCache[key] = 4;
			return ctx[key];
		} else if (globalProperties = appContext.config.globalProperties, hasOwn(globalProperties, key)) return globalProperties[key];
		else if (!!(process.env.NODE_ENV !== "production") && currentRenderingInstance && (!isString(key) || key.indexOf("__v") !== 0)) {
			if (data !== EMPTY_OBJ && isReservedPrefix(key[0]) && hasOwn(data, key)) warn$1(`Property ${JSON.stringify(key)} must be accessed via $data because it starts with a reserved character ("$" or "_") and is not proxied on the render context.`);
			else if (instance === currentRenderingInstance) warn$1(`Property ${JSON.stringify(key)} was accessed during render but is not defined on instance.`);
		}
	},
	set({ _: instance }, key, value) {
		const { data, setupState, ctx } = instance;
		if (hasSetupBinding(setupState, key)) {
			setupState[key] = value;
			return true;
		} else if (!!(process.env.NODE_ENV !== "production") && setupState.__isScriptSetup && hasOwn(setupState, key)) {
			warn$1(`Cannot mutate <script setup> binding "${key}" from Options API.`);
			return false;
		} else if (__VUE_OPTIONS_API__ && data !== EMPTY_OBJ && hasOwn(data, key)) {
			data[key] = value;
			return true;
		} else if (hasOwn(instance.props, key)) {
			process.env.NODE_ENV !== "production" && warn$1(`Attempting to mutate prop "${key}". Props are readonly.`);
			return false;
		}
		if (key[0] === "$" && key.slice(1) in instance) {
			process.env.NODE_ENV !== "production" && warn$1(`Attempting to mutate public property "${key}". Properties starting with $ are reserved and readonly.`);
			return false;
		} else if (!!(process.env.NODE_ENV !== "production") && key in instance.appContext.config.globalProperties) Object.defineProperty(ctx, key, {
			enumerable: true,
			configurable: true,
			value
		});
		else ctx[key] = value;
		return true;
	},
	has({ _: { data, setupState, accessCache, ctx, appContext, props, type } }, key) {
		let cssModules;
		return !!(accessCache[key] || __VUE_OPTIONS_API__ && data !== EMPTY_OBJ && key[0] !== "$" && hasOwn(data, key) || hasSetupBinding(setupState, key) || hasOwn(props, key) || hasOwn(ctx, key) || hasOwn(publicPropertiesMap, key) || hasOwn(appContext.config.globalProperties, key) || (cssModules = type.__cssModules) && cssModules[key]);
	},
	defineProperty(target, key, descriptor) {
		if (descriptor.get != null) target._.accessCache[key] = 0;
		else if (hasOwn(descriptor, "value")) this.set(target, key, descriptor.value, null);
		return Reflect.defineProperty(target, key, descriptor);
	}
};
if (!!(process.env.NODE_ENV !== "production") && true) PublicInstanceProxyHandlers.ownKeys = (target) => {
	warn$1(`Avoid app logic that relies on enumerating keys on a component instance. The keys will be empty in production mode to avoid performance overhead.`);
	return Reflect.ownKeys(target);
};
function normalizePropsOrEmits(props) {
	return isArray(props) ? props.reduce((normalized, p) => (normalized[p] = null, normalized), {}) : props;
}
var shouldCacheAccess = true;
function resolveMergedOptions(instance) {
	const base = instance.type;
	const { mixins, extends: extendsOptions } = base;
	const { mixins: globalMixins, optionsCache: cache, config: { optionMergeStrategies } } = instance.appContext;
	const cached = cache.get(base);
	let resolved;
	if (cached) resolved = cached;
	else if (!globalMixins.length && !mixins && !extendsOptions) resolved = base;
	else {
		resolved = {};
		if (globalMixins.length) globalMixins.forEach((m) => mergeOptions(resolved, m, optionMergeStrategies, true));
		mergeOptions(resolved, base, optionMergeStrategies);
	}
	if (isObject(base)) cache.set(base, resolved);
	return resolved;
}
function mergeOptions(to, from, strats, asMixin = false) {
	const { mixins, extends: extendsOptions } = from;
	if (extendsOptions) mergeOptions(to, extendsOptions, strats, true);
	if (mixins) mixins.forEach((m) => mergeOptions(to, m, strats, true));
	for (const key in from) if (asMixin && key === "expose") process.env.NODE_ENV !== "production" && warn$1(`"expose" option is ignored when declared in mixins or extends. It should only be declared in the base component itself.`);
	else {
		const strat = internalOptionMergeStrats[key] || strats && strats[key];
		to[key] = strat ? strat(to[key], from[key]) : from[key];
	}
	return to;
}
var internalOptionMergeStrats = {
	data: mergeDataFn,
	props: mergeEmitsOrPropsOptions,
	emits: mergeEmitsOrPropsOptions,
	methods: mergeObjectOptions,
	computed: mergeObjectOptions,
	beforeCreate: mergeAsArray,
	created: mergeAsArray,
	beforeMount: mergeAsArray,
	mounted: mergeAsArray,
	beforeUpdate: mergeAsArray,
	updated: mergeAsArray,
	beforeDestroy: mergeAsArray,
	beforeUnmount: mergeAsArray,
	destroyed: mergeAsArray,
	unmounted: mergeAsArray,
	activated: mergeAsArray,
	deactivated: mergeAsArray,
	errorCaptured: mergeAsArray,
	serverPrefetch: mergeAsArray,
	components: mergeObjectOptions,
	directives: mergeObjectOptions,
	watch: mergeWatchOptions,
	provide: mergeDataFn,
	inject: mergeInject
};
function mergeDataFn(to, from) {
	if (!from) return to;
	if (!to) return from;
	return function mergedDataFn() {
		return extend(isFunction(to) ? to.call(this, this) : to, isFunction(from) ? from.call(this, this) : from);
	};
}
function mergeInject(to, from) {
	return mergeObjectOptions(normalizeInject(to), normalizeInject(from));
}
function normalizeInject(raw) {
	if (isArray(raw)) {
		const res = {};
		for (let i = 0; i < raw.length; i++) res[raw[i]] = raw[i];
		return res;
	}
	return raw;
}
function mergeAsArray(to, from) {
	return to ? [...new Set([].concat(to, from))] : from;
}
function mergeObjectOptions(to, from) {
	return to ? extend(/* @__PURE__ */ Object.create(null), to, from) : from;
}
function mergeEmitsOrPropsOptions(to, from) {
	if (to) {
		if (isArray(to) && isArray(from)) return [.../* @__PURE__ */ new Set([...to, ...from])];
		return extend(/* @__PURE__ */ Object.create(null), normalizePropsOrEmits(to), normalizePropsOrEmits(from != null ? from : {}));
	} else return from;
}
function mergeWatchOptions(to, from) {
	if (!to) return from;
	if (!from) return to;
	const merged = extend(/* @__PURE__ */ Object.create(null), to);
	for (const key in from) merged[key] = mergeAsArray(to[key], from[key]);
	return merged;
}
var currentApp = null;
var internalObjectProto = {};
var isInternalObject = (obj) => Object.getPrototypeOf(obj) === internalObjectProto;
var queuePostRenderEffect = queueEffectWithSuspense;
var isSuspense = (type) => type.__isSuspense;
function queueEffectWithSuspense(fn, suspense) {
	if (suspense && suspense.pendingBranch) if (isArray(fn)) suspense.effects.push(...fn);
	else suspense.effects.push(fn);
	else queuePostFlushCb(fn);
}
var Fragment = /* @__PURE__ */ Symbol.for("v-fgt");
var Text = /* @__PURE__ */ Symbol.for("v-txt");
var Comment = /* @__PURE__ */ Symbol.for("v-cmt");
var currentBlock = null;
var isBlockTreeEnabled = 1;
function isVNode(value) {
	return value ? value.__v_isVNode === true : false;
}
var vnodeArgsTransformer;
var createVNodeWithArgsTransform = (...args) => {
	return _createVNode(...vnodeArgsTransformer ? vnodeArgsTransformer(args, currentRenderingInstance) : args);
};
var normalizeKey = ({ key }) => key != null ? key : null;
var normalizeRef = ({ ref, ref_key, ref_for }) => {
	if (typeof ref === "number") ref = "" + ref;
	return ref != null ? isString(ref) || /* @__PURE__ */ isRef(ref) || isFunction(ref) ? {
		i: currentRenderingInstance,
		r: ref,
		k: ref_key,
		f: !!ref_for
	} : ref : null;
};
function createBaseVNode(type, props = null, children = null, patchFlag = 0, dynamicProps = null, shapeFlag = type === Fragment ? 0 : 1, isBlockNode = false, needFullChildrenNormalization = false) {
	const vnode = {
		__v_isVNode: true,
		__v_skip: true,
		type,
		props,
		key: props && normalizeKey(props),
		ref: props && normalizeRef(props),
		scopeId: currentScopeId,
		slotScopeIds: null,
		children,
		component: null,
		suspense: null,
		ssContent: null,
		ssFallback: null,
		dirs: null,
		transition: null,
		el: null,
		anchor: null,
		target: null,
		targetStart: null,
		targetAnchor: null,
		staticCount: 0,
		shapeFlag,
		patchFlag,
		dynamicProps,
		dynamicChildren: null,
		appContext: null,
		ctx: currentRenderingInstance
	};
	if (needFullChildrenNormalization) {
		normalizeChildren(vnode, children);
		if (shapeFlag & 128) type.normalize(vnode);
	} else if (children) vnode.shapeFlag |= isString(children) ? 8 : 16;
	if (!!(process.env.NODE_ENV !== "production") && vnode.key !== vnode.key) warn$1(`VNode created with invalid key (NaN). VNode type:`, vnode.type);
	if (isBlockTreeEnabled > 0 && !isBlockNode && currentBlock && (vnode.patchFlag > 0 || shapeFlag & 6) && vnode.patchFlag !== 32) currentBlock.push(vnode);
	return vnode;
}
var createVNode = !!(process.env.NODE_ENV !== "production") ? createVNodeWithArgsTransform : _createVNode;
function _createVNode(type, props = null, children = null, patchFlag = 0, dynamicProps = null, isBlockNode = false) {
	if (!type || type === NULL_DYNAMIC_COMPONENT) {
		if (!!(process.env.NODE_ENV !== "production") && !type) warn$1(`Invalid vnode type when creating vnode: ${type}.`);
		type = Comment;
	}
	if (isVNode(type)) {
		const cloned = cloneVNode(type, props, true);
		if (children) normalizeChildren(cloned, children);
		if (isBlockTreeEnabled > 0 && !isBlockNode && currentBlock) if (cloned.shapeFlag & 6) currentBlock[currentBlock.indexOf(type)] = cloned;
		else currentBlock.push(cloned);
		cloned.patchFlag = -2;
		return cloned;
	}
	if (isClassComponent(type)) type = type.__vccOpts;
	if (props) {
		props = guardReactiveProps(props);
		let { class: klass, style } = props;
		if (klass && !isString(klass)) props.class = normalizeClass(klass);
		if (isObject(style)) {
			if (/* @__PURE__ */ isProxy(style) && !isArray(style)) style = extend({}, style);
			props.style = normalizeStyle(style);
		}
	}
	const shapeFlag = isString(type) ? 1 : isSuspense(type) ? 128 : isTeleport(type) ? 64 : isObject(type) ? 4 : isFunction(type) ? 2 : 0;
	if (!!(process.env.NODE_ENV !== "production") && shapeFlag & 4 && /* @__PURE__ */ isProxy(type)) {
		type = /* @__PURE__ */ toRaw(type);
		warn$1(`Vue received a Component that was made a reactive object. This can lead to unnecessary performance overhead and should be avoided by marking the component with \`markRaw\` or using \`shallowRef\` instead of \`ref\`.`, `
Component that was made reactive: `, type);
	}
	return createBaseVNode(type, props, children, patchFlag, dynamicProps, shapeFlag, isBlockNode, true);
}
function guardReactiveProps(props) {
	if (!props) return null;
	return /* @__PURE__ */ isProxy(props) || isInternalObject(props) ? extend({}, props) : props;
}
function cloneVNode(vnode, extraProps, mergeRef = false, cloneTransition = false) {
	const { props, ref, patchFlag, children, transition } = vnode;
	const mergedProps = extraProps ? mergeProps(props || {}, extraProps) : props;
	const cloned = {
		__v_isVNode: true,
		__v_skip: true,
		type: vnode.type,
		props: mergedProps,
		key: mergedProps && normalizeKey(mergedProps),
		ref: extraProps && extraProps.ref ? mergeRef && ref ? isArray(ref) ? ref.concat(normalizeRef(extraProps)) : [ref, normalizeRef(extraProps)] : normalizeRef(extraProps) : ref,
		scopeId: vnode.scopeId,
		slotScopeIds: vnode.slotScopeIds,
		children: !!(process.env.NODE_ENV !== "production") && patchFlag === -1 && isArray(children) ? children.map(deepCloneVNode) : children,
		target: vnode.target,
		targetStart: vnode.targetStart,
		targetAnchor: vnode.targetAnchor,
		staticCount: vnode.staticCount,
		shapeFlag: vnode.shapeFlag,
		patchFlag: extraProps && vnode.type !== Fragment ? patchFlag === -1 ? 16 : patchFlag | 16 : patchFlag,
		dynamicProps: vnode.dynamicProps,
		dynamicChildren: vnode.dynamicChildren,
		appContext: vnode.appContext,
		dirs: vnode.dirs,
		transition,
		component: vnode.component,
		suspense: vnode.suspense,
		ssContent: vnode.ssContent && cloneVNode(vnode.ssContent),
		ssFallback: vnode.ssFallback && cloneVNode(vnode.ssFallback),
		placeholder: vnode.placeholder,
		el: vnode.el,
		anchor: vnode.anchor,
		ctx: vnode.ctx,
		ce: vnode.ce
	};
	if (transition && cloneTransition) setTransitionHooks(cloned, transition.clone(cloned));
	return cloned;
}
function deepCloneVNode(vnode) {
	const cloned = cloneVNode(vnode);
	if (isArray(vnode.children)) cloned.children = vnode.children.map(deepCloneVNode);
	return cloned;
}
function createTextVNode(text = " ", flag = 0) {
	return createVNode(Text, null, text, flag);
}
function normalizeChildren(vnode, children) {
	let type = 0;
	const { shapeFlag } = vnode;
	if (children == null) children = null;
	else if (isArray(children)) type = 16;
	else if (typeof children === "object") if (shapeFlag & 65) {
		const slot = children.default;
		if (slot) {
			slot._c && (slot._d = false);
			normalizeChildren(vnode, slot());
			slot._c && (slot._d = true);
		}
		return;
	} else {
		type = 32;
		const slotFlag = children._;
		if (!slotFlag && !isInternalObject(children)) children._ctx = currentRenderingInstance;
		else if (slotFlag === 3 && currentRenderingInstance) if (currentRenderingInstance.slots._ === 1) children._ = 1;
		else {
			children._ = 2;
			vnode.patchFlag |= 1024;
		}
	}
	else if (isFunction(children)) {
		children = {
			default: children,
			_ctx: currentRenderingInstance
		};
		type = 32;
	} else {
		children = String(children);
		if (shapeFlag & 64) {
			type = 16;
			children = [createTextVNode(children)];
		} else type = 8;
	}
	vnode.children = children;
	vnode.shapeFlag |= type;
}
function mergeProps(...args) {
	const ret = {};
	for (let i = 0; i < args.length; i++) {
		const toMerge = args[i];
		for (const key in toMerge) if (key === "class") {
			if (ret.class !== toMerge.class) ret.class = normalizeClass([ret.class, toMerge.class]);
		} else if (key === "style") ret.style = normalizeStyle([ret.style, toMerge.style]);
		else if (isOn(key)) {
			const existing = ret[key];
			const incoming = toMerge[key];
			if (incoming && existing !== incoming && !(isArray(existing) && existing.includes(incoming))) ret[key] = existing ? [].concat(existing, incoming) : incoming;
			else if (incoming == null && existing == null && !isModelListener(key)) ret[key] = incoming;
		} else if (key !== "") ret[key] = toMerge[key];
	}
	return ret;
}
var currentInstance = null;
var getCurrentInstance = () => currentInstance || currentRenderingInstance;
var internalSetCurrentInstance;
{
	const g = getGlobalThis();
	const registerGlobalSetter = (key, setter) => {
		let setters;
		if (!(setters = g[key])) setters = g[key] = [];
		setters.push(setter);
		return (v) => {
			if (setters.length > 1) setters.forEach((set) => set(v));
			else setters[0](v);
		};
	};
	internalSetCurrentInstance = registerGlobalSetter(`__VUE_INSTANCE_SETTERS__`, (v) => currentInstance = v);
	registerGlobalSetter(`__VUE_SSR_SETTERS__`, (v) => isInSSRComponentSetup = v);
}
var setCurrentInstance = (instance) => {
	const prev = currentInstance;
	internalSetCurrentInstance(instance);
	instance.scope.on();
	return () => {
		instance.scope.off();
		internalSetCurrentInstance(prev);
	};
};
function isStatefulComponent(instance) {
	return instance.vnode.shapeFlag & 4;
}
var isInSSRComponentSetup = false;
process.env.NODE_ENV;
function getComponentPublicInstance(instance) {
	if (instance.exposed) return instance.exposeProxy || (instance.exposeProxy = new Proxy(proxyRefs(markRaw(instance.exposed)), {
		get(target, key) {
			if (key in target) return target[key];
			else if (key in publicPropertiesMap) return publicPropertiesMap[key](instance);
		},
		has(target, key) {
			return key in target || key in publicPropertiesMap;
		}
	}));
	else return instance.proxy;
}
var classifyRE = /(?:^|[-_])\w/g;
var classify = (str) => str.replace(classifyRE, (c) => c.toUpperCase()).replace(/[-_]/g, "");
function getComponentName(Component, includeInferred = true) {
	return isFunction(Component) ? Component.displayName || Component.name : Component.name || includeInferred && Component.__name;
}
function formatComponentName(instance, Component, isRoot = false) {
	let name = getComponentName(Component);
	if (!name && Component.__file) {
		const match = Component.__file.match(/([^/\\]+)\.\w+$/);
		if (match) name = match[1];
	}
	if (!name && instance) {
		const inferFromRegistry = (registry) => {
			for (const key in registry) if (registry[key] === Component) return key;
		};
		name = inferFromRegistry(instance.components) || instance.parent && inferFromRegistry(instance.parent.type.components) || inferFromRegistry(instance.appContext.components);
	}
	return name ? classify(name) : isRoot ? `App` : `Anonymous`;
}
function isClassComponent(value) {
	return isFunction(value) && "__vccOpts" in value;
}
var computed = (getterOrOptions, debugOptions) => {
	const c = /* @__PURE__ */ computed$1(getterOrOptions, debugOptions, isInSSRComponentSetup);
	if (!!(process.env.NODE_ENV !== "production")) {
		const i = getCurrentInstance();
		if (i && i.appContext.config.warnRecursiveComputed) c._warnRecursive = true;
	}
	return c;
};
function initCustomFormatter() {
	if (!!!(process.env.NODE_ENV !== "production") || typeof window === "undefined") return;
	const vueStyle = { style: "color:#3ba776" };
	const numberStyle = { style: "color:#1677ff" };
	const stringStyle = { style: "color:#f5222d" };
	const keywordStyle = { style: "color:#eb2f96" };
	const formatter = {
		__vue_custom_formatter: true,
		header(obj) {
			if (!isObject(obj)) return null;
			if (obj.__isVue) return [
				"div",
				vueStyle,
				`VueInstance`
			];
			else if (/* @__PURE__ */ isRef(obj)) {
				pauseTracking();
				const value = obj.value;
				resetTracking();
				return [
					"div",
					{},
					[
						"span",
						vueStyle,
						genRefFlag(obj)
					],
					"<",
					formatValue(value),
					`>`
				];
			} else if (/* @__PURE__ */ isReactive(obj)) return [
				"div",
				{},
				[
					"span",
					vueStyle,
					/* @__PURE__ */ isShallow(obj) ? "ShallowReactive" : "Reactive"
				],
				"<",
				formatValue(obj),
				`>${/* @__PURE__ */ isReadonly$1(obj) ? ` (readonly)` : ``}`
			];
			else if (/* @__PURE__ */ isReadonly$1(obj)) return [
				"div",
				{},
				[
					"span",
					vueStyle,
					/* @__PURE__ */ isShallow(obj) ? "ShallowReadonly" : "Readonly"
				],
				"<",
				formatValue(obj),
				">"
			];
			return null;
		},
		hasBody(obj) {
			return obj && obj.__isVue;
		},
		body(obj) {
			if (obj && obj.__isVue) return [
				"div",
				{},
				...formatInstance(obj.$)
			];
		}
	};
	function formatInstance(instance) {
		const blocks = [];
		if (instance.type.props && instance.props) blocks.push(createInstanceBlock("props", /* @__PURE__ */ toRaw(instance.props)));
		if (instance.setupState !== EMPTY_OBJ) blocks.push(createInstanceBlock("setup", instance.setupState));
		if (instance.data !== EMPTY_OBJ) blocks.push(createInstanceBlock("data", /* @__PURE__ */ toRaw(instance.data)));
		const computed = extractKeys(instance, "computed");
		if (computed) blocks.push(createInstanceBlock("computed", computed));
		const injected = extractKeys(instance, "inject");
		if (injected) blocks.push(createInstanceBlock("injected", injected));
		blocks.push([
			"div",
			{},
			[
				"span",
				{ style: keywordStyle.style + ";opacity:0.66" },
				"$ (internal): "
			],
			["object", { object: instance }]
		]);
		return blocks;
	}
	function createInstanceBlock(type, target) {
		target = extend({}, target);
		if (!Object.keys(target).length) return ["span", {}];
		return [
			"div",
			{ style: "line-height:1.25em;margin-bottom:0.6em" },
			[
				"div",
				{ style: "color:#476582" },
				type
			],
			[
				"div",
				{ style: "padding-left:1.25em" },
				...Object.keys(target).map((key) => {
					return [
						"div",
						{},
						[
							"span",
							keywordStyle,
							key + ": "
						],
						formatValue(target[key], false)
					];
				})
			]
		];
	}
	function formatValue(v, asRaw = true) {
		if (typeof v === "number") return [
			"span",
			numberStyle,
			v
		];
		else if (typeof v === "string") return [
			"span",
			stringStyle,
			JSON.stringify(v)
		];
		else if (typeof v === "boolean") return [
			"span",
			keywordStyle,
			v
		];
		else if (isObject(v)) return ["object", { object: asRaw ? /* @__PURE__ */ toRaw(v) : v }];
		else return [
			"span",
			stringStyle,
			String(v)
		];
	}
	function extractKeys(instance, type) {
		const Comp = instance.type;
		if (isFunction(Comp)) return;
		const extracted = {};
		for (const key in instance.ctx) if (isKeyOfType(Comp, key, type)) extracted[key] = instance.ctx[key];
		return extracted;
	}
	function isKeyOfType(Comp, key, type) {
		const opts = Comp[type];
		if (isArray(opts) && opts.includes(key) || isObject(opts) && key in opts) return true;
		if (Comp.extends && isKeyOfType(Comp.extends, key, type)) return true;
		if (Comp.mixins && Comp.mixins.some((m) => isKeyOfType(m, key, type))) return true;
	}
	function genRefFlag(v) {
		if (/* @__PURE__ */ isShallow(v)) return `ShallowRef`;
		if (v.effect) return `ComputedRef`;
		return `Ref`;
	}
	if (window.devtoolsFormatters) window.devtoolsFormatters.push(formatter);
	else window.devtoolsFormatters = [formatter];
}
process.env.NODE_ENV;
process.env.NODE_ENV;
process.env.NODE_ENV;
//#endregion
//#region node_modules/vue/dist/vue.runtime.esm-bundler.js
/**
* vue v3.5.34
* (c) 2018-present Yuxi (Evan) You and Vue contributors
* @license MIT
**/
function initDev() {
	initCustomFormatter();
}
if (!!(process.env.NODE_ENV !== "production")) initDev();
//#endregion
//#region node_modules/vue-demi/lib/index.mjs
function set(target, key, val) {
	if (Array.isArray(target)) {
		target.length = Math.max(target.length, key);
		target.splice(key, 1, val);
		return val;
	}
	target[key] = val;
	return val;
}
function del(target, key) {
	if (Array.isArray(target)) {
		target.splice(key, 1);
		return;
	}
	delete target[key];
}
//#endregion
//#region node_modules/@vue/devtools-api/lib/esm/env.js
function getDevtoolsGlobalHook() {
	return getTarget().__VUE_DEVTOOLS_GLOBAL_HOOK__;
}
function getTarget() {
	return typeof navigator !== "undefined" && typeof window !== "undefined" ? window : typeof globalThis !== "undefined" ? globalThis : {};
}
var isProxyAvailable = typeof Proxy === "function";
//#endregion
//#region node_modules/@vue/devtools-api/lib/esm/const.js
var HOOK_SETUP = "devtools-plugin:setup";
var HOOK_PLUGIN_SETTINGS_SET = "plugin:settings:set";
//#endregion
//#region node_modules/@vue/devtools-api/lib/esm/time.js
var supported;
var perf;
function isPerformanceSupported() {
	var _a;
	if (supported !== void 0) return supported;
	if (typeof window !== "undefined" && window.performance) {
		supported = true;
		perf = window.performance;
	} else if (typeof globalThis !== "undefined" && ((_a = globalThis.perf_hooks) === null || _a === void 0 ? void 0 : _a.performance)) {
		supported = true;
		perf = globalThis.perf_hooks.performance;
	} else supported = false;
	return supported;
}
function now() {
	return isPerformanceSupported() ? perf.now() : Date.now();
}
//#endregion
//#region node_modules/@vue/devtools-api/lib/esm/proxy.js
var ApiProxy = class {
	constructor(plugin, hook) {
		this.target = null;
		this.targetQueue = [];
		this.onQueue = [];
		this.plugin = plugin;
		this.hook = hook;
		const defaultSettings = {};
		if (plugin.settings) for (const id in plugin.settings) defaultSettings[id] = plugin.settings[id].defaultValue;
		const localSettingsSaveId = `__vue-devtools-plugin-settings__${plugin.id}`;
		let currentSettings = Object.assign({}, defaultSettings);
		try {
			const raw = localStorage.getItem(localSettingsSaveId);
			const data = JSON.parse(raw);
			Object.assign(currentSettings, data);
		} catch (e) {}
		this.fallbacks = {
			getSettings() {
				return currentSettings;
			},
			setSettings(value) {
				try {
					localStorage.setItem(localSettingsSaveId, JSON.stringify(value));
				} catch (e) {}
				currentSettings = value;
			},
			now() {
				return now();
			}
		};
		if (hook) hook.on(HOOK_PLUGIN_SETTINGS_SET, (pluginId, value) => {
			if (pluginId === this.plugin.id) this.fallbacks.setSettings(value);
		});
		this.proxiedOn = new Proxy({}, { get: (_target, prop) => {
			if (this.target) return this.target.on[prop];
			else return (...args) => {
				this.onQueue.push({
					method: prop,
					args
				});
			};
		} });
		this.proxiedTarget = new Proxy({}, { get: (_target, prop) => {
			if (this.target) return this.target[prop];
			else if (prop === "on") return this.proxiedOn;
			else if (Object.keys(this.fallbacks).includes(prop)) return (...args) => {
				this.targetQueue.push({
					method: prop,
					args,
					resolve: () => {}
				});
				return this.fallbacks[prop](...args);
			};
			else return (...args) => {
				return new Promise((resolve) => {
					this.targetQueue.push({
						method: prop,
						args,
						resolve
					});
				});
			};
		} });
	}
	async setRealTarget(target) {
		this.target = target;
		for (const item of this.onQueue) this.target.on[item.method](...item.args);
		for (const item of this.targetQueue) item.resolve(await this.target[item.method](...item.args));
	}
};
//#endregion
//#region node_modules/@vue/devtools-api/lib/esm/index.js
function setupDevtoolsPlugin(pluginDescriptor, setupFn) {
	const descriptor = pluginDescriptor;
	const target = getTarget();
	const hook = getDevtoolsGlobalHook();
	const enableProxy = isProxyAvailable && descriptor.enableEarlyProxy;
	if (hook && (target.__VUE_DEVTOOLS_PLUGIN_API_AVAILABLE__ || !enableProxy)) hook.emit(HOOK_SETUP, pluginDescriptor, setupFn);
	else {
		const proxy = enableProxy ? new ApiProxy(descriptor, hook) : null;
		(target.__VUE_DEVTOOLS_PLUGINS__ = target.__VUE_DEVTOOLS_PLUGINS__ || []).push({
			pluginDescriptor: descriptor,
			setupFn,
			proxy
		});
		if (proxy) setupFn(proxy.proxiedTarget);
	}
}
//#endregion
//#region node_modules/pinia/dist/pinia.mjs
/*!
* pinia v2.3.1
* (c) 2025 Eduardo San Martin Morote
* @license MIT
*/
/**
* setActivePinia must be called to handle SSR at the top of functions like
* `fetch`, `setup`, `serverPrefetch` and others
*/
var activePinia;
/**
* Sets or unsets the active pinia. Used in SSR and internally when calling
* actions and getters
*
* @param pinia - Pinia instance
*/
var setActivePinia = (pinia) => activePinia = pinia;
var piniaSymbol = process.env.NODE_ENV !== "production" ? Symbol("pinia") : /* istanbul ignore next */ Symbol();
function isPlainObject(o) {
	return o && typeof o === "object" && Object.prototype.toString.call(o) === "[object Object]" && typeof o.toJSON !== "function";
}
/**
* Possible types for SubscriptionCallback
*/
var MutationType;
(function(MutationType) {
	/**
	* Direct mutation of the state:
	*
	* - `store.name = 'new name'`
	* - `store.$state.name = 'new name'`
	* - `store.list.push('new item')`
	*/
	MutationType["direct"] = "direct";
	/**
	* Mutated the state with `$patch` and an object
	*
	* - `store.$patch({ name: 'newName' })`
	*/
	MutationType["patchObject"] = "patch object";
	/**
	* Mutated the state with `$patch` and a function
	*
	* - `store.$patch(state => state.name = 'newName')`
	*/
	MutationType["patchFunction"] = "patch function";
})(MutationType || (MutationType = {}));
var IS_CLIENT = typeof window !== "undefined";
var _global = typeof window === "object" && window.window === window ? window : typeof self === "object" && self.self === self ? self : typeof global === "object" && global.global === global ? global : typeof globalThis === "object" ? globalThis : { HTMLElement: null };
function bom(blob, { autoBom = false } = {}) {
	if (autoBom && /^\s*(?:text\/\S*|application\/xml|\S*\/\S*\+xml)\s*;.*charset\s*=\s*utf-8/i.test(blob.type)) return new Blob([String.fromCharCode(65279), blob], { type: blob.type });
	return blob;
}
function download(url, name, opts) {
	const xhr = new XMLHttpRequest();
	xhr.open("GET", url);
	xhr.responseType = "blob";
	xhr.onload = function() {
		saveAs(xhr.response, name, opts);
	};
	xhr.onerror = function() {
		console.error("could not download file");
	};
	xhr.send();
}
function corsEnabled(url) {
	const xhr = new XMLHttpRequest();
	xhr.open("HEAD", url, false);
	try {
		xhr.send();
	} catch (e) {}
	return xhr.status >= 200 && xhr.status <= 299;
}
function click(node) {
	try {
		node.dispatchEvent(new MouseEvent("click"));
	} catch (e) {
		const evt = document.createEvent("MouseEvents");
		evt.initMouseEvent("click", true, true, window, 0, 0, 0, 80, 20, false, false, false, false, 0, null);
		node.dispatchEvent(evt);
	}
}
var _navigator = typeof navigator === "object" ? navigator : { userAgent: "" };
var isMacOSWebView = /Macintosh/.test(_navigator.userAgent) && /AppleWebKit/.test(_navigator.userAgent) && !/Safari/.test(_navigator.userAgent);
var saveAs = !IS_CLIENT ? () => {} : typeof HTMLAnchorElement !== "undefined" && "download" in HTMLAnchorElement.prototype && !isMacOSWebView ? downloadSaveAs : "msSaveOrOpenBlob" in _navigator ? msSaveAs : fileSaverSaveAs;
function downloadSaveAs(blob, name = "download", opts) {
	const a = document.createElement("a");
	a.download = name;
	a.rel = "noopener";
	if (typeof blob === "string") {
		a.href = blob;
		if (a.origin !== location.origin) if (corsEnabled(a.href)) download(blob, name, opts);
		else {
			a.target = "_blank";
			click(a);
		}
		else click(a);
	} else {
		a.href = URL.createObjectURL(blob);
		setTimeout(function() {
			URL.revokeObjectURL(a.href);
		}, 4e4);
		setTimeout(function() {
			click(a);
		}, 0);
	}
}
function msSaveAs(blob, name = "download", opts) {
	if (typeof blob === "string") if (corsEnabled(blob)) download(blob, name, opts);
	else {
		const a = document.createElement("a");
		a.href = blob;
		a.target = "_blank";
		setTimeout(function() {
			click(a);
		});
	}
	else navigator.msSaveOrOpenBlob(bom(blob, opts), name);
}
function fileSaverSaveAs(blob, name, opts, popup) {
	popup = popup || open("", "_blank");
	if (popup) popup.document.title = popup.document.body.innerText = "downloading...";
	if (typeof blob === "string") return download(blob, name, opts);
	const force = blob.type === "application/octet-stream";
	const isSafari = /constructor/i.test(String(_global.HTMLElement)) || "safari" in _global;
	const isChromeIOS = /CriOS\/[\d]+/.test(navigator.userAgent);
	if ((isChromeIOS || force && isSafari || isMacOSWebView) && typeof FileReader !== "undefined") {
		const reader = new FileReader();
		reader.onloadend = function() {
			let url = reader.result;
			if (typeof url !== "string") {
				popup = null;
				throw new Error("Wrong reader.result type");
			}
			url = isChromeIOS ? url : url.replace(/^data:[^;]*;/, "data:attachment/file;");
			if (popup) popup.location.href = url;
			else location.assign(url);
			popup = null;
		};
		reader.readAsDataURL(blob);
	} else {
		const url = URL.createObjectURL(blob);
		if (popup) popup.location.assign(url);
		else location.href = url;
		popup = null;
		setTimeout(function() {
			URL.revokeObjectURL(url);
		}, 4e4);
	}
}
/**
* Shows a toast or console.log
*
* @param message - message to log
* @param type - different color of the tooltip
*/
function toastMessage(message, type) {
	const piniaMessage = "🍍 " + message;
	if (typeof __VUE_DEVTOOLS_TOAST__ === "function") __VUE_DEVTOOLS_TOAST__(piniaMessage, type);
	else if (type === "error") console.error(piniaMessage);
	else if (type === "warn") console.warn(piniaMessage);
	else console.log(piniaMessage);
}
function isPinia(o) {
	return "_a" in o && "install" in o;
}
/**
* This file contain devtools actions, they are not Pinia actions.
*/
function checkClipboardAccess() {
	if (!("clipboard" in navigator)) {
		toastMessage(`Your browser doesn't support the Clipboard API`, "error");
		return true;
	}
}
function checkNotFocusedError(error) {
	if (error instanceof Error && error.message.toLowerCase().includes("document is not focused")) {
		toastMessage("You need to activate the \"Emulate a focused page\" setting in the \"Rendering\" panel of devtools.", "warn");
		return true;
	}
	return false;
}
async function actionGlobalCopyState(pinia) {
	if (checkClipboardAccess()) return;
	try {
		await navigator.clipboard.writeText(JSON.stringify(pinia.state.value));
		toastMessage("Global state copied to clipboard.");
	} catch (error) {
		if (checkNotFocusedError(error)) return;
		toastMessage(`Failed to serialize the state. Check the console for more details.`, "error");
		console.error(error);
	}
}
async function actionGlobalPasteState(pinia) {
	if (checkClipboardAccess()) return;
	try {
		loadStoresState(pinia, JSON.parse(await navigator.clipboard.readText()));
		toastMessage("Global state pasted from clipboard.");
	} catch (error) {
		if (checkNotFocusedError(error)) return;
		toastMessage(`Failed to deserialize the state from clipboard. Check the console for more details.`, "error");
		console.error(error);
	}
}
async function actionGlobalSaveState(pinia) {
	try {
		saveAs(new Blob([JSON.stringify(pinia.state.value)], { type: "text/plain;charset=utf-8" }), "pinia-state.json");
	} catch (error) {
		toastMessage(`Failed to export the state as JSON. Check the console for more details.`, "error");
		console.error(error);
	}
}
var fileInput;
function getFileOpener() {
	if (!fileInput) {
		fileInput = document.createElement("input");
		fileInput.type = "file";
		fileInput.accept = ".json";
	}
	function openFile() {
		return new Promise((resolve, reject) => {
			fileInput.onchange = async () => {
				const files = fileInput.files;
				if (!files) return resolve(null);
				const file = files.item(0);
				if (!file) return resolve(null);
				return resolve({
					text: await file.text(),
					file
				});
			};
			fileInput.oncancel = () => resolve(null);
			fileInput.onerror = reject;
			fileInput.click();
		});
	}
	return openFile;
}
async function actionGlobalOpenStateFile(pinia) {
	try {
		const result = await getFileOpener()();
		if (!result) return;
		const { text, file } = result;
		loadStoresState(pinia, JSON.parse(text));
		toastMessage(`Global state imported from "${file.name}".`);
	} catch (error) {
		toastMessage(`Failed to import the state from JSON. Check the console for more details.`, "error");
		console.error(error);
	}
}
function loadStoresState(pinia, state) {
	for (const key in state) {
		const storeState = pinia.state.value[key];
		if (storeState) Object.assign(storeState, state[key]);
		else pinia.state.value[key] = state[key];
	}
}
function formatDisplay(display) {
	return { _custom: { display } };
}
var PINIA_ROOT_LABEL = "🍍 Pinia (root)";
var PINIA_ROOT_ID = "_root";
function formatStoreForInspectorTree(store) {
	return isPinia(store) ? {
		id: PINIA_ROOT_ID,
		label: PINIA_ROOT_LABEL
	} : {
		id: store.$id,
		label: store.$id
	};
}
function formatStoreForInspectorState(store) {
	if (isPinia(store)) {
		const storeNames = Array.from(store._s.keys());
		const storeMap = store._s;
		return {
			state: storeNames.map((storeId) => ({
				editable: true,
				key: storeId,
				value: store.state.value[storeId]
			})),
			getters: storeNames.filter((id) => storeMap.get(id)._getters).map((id) => {
				const store = storeMap.get(id);
				return {
					editable: false,
					key: id,
					value: store._getters.reduce((getters, key) => {
						getters[key] = store[key];
						return getters;
					}, {})
				};
			})
		};
	}
	const state = { state: Object.keys(store.$state).map((key) => ({
		editable: true,
		key,
		value: store.$state[key]
	})) };
	if (store._getters && store._getters.length) state.getters = store._getters.map((getterName) => ({
		editable: false,
		key: getterName,
		value: store[getterName]
	}));
	if (store._customProperties.size) state.customProperties = Array.from(store._customProperties).map((key) => ({
		editable: true,
		key,
		value: store[key]
	}));
	return state;
}
function formatEventData(events) {
	if (!events) return {};
	if (Array.isArray(events)) return events.reduce((data, event) => {
		data.keys.push(event.key);
		data.operations.push(event.type);
		data.oldValue[event.key] = event.oldValue;
		data.newValue[event.key] = event.newValue;
		return data;
	}, {
		oldValue: {},
		keys: [],
		operations: [],
		newValue: {}
	});
	else return {
		operation: formatDisplay(events.type),
		key: formatDisplay(events.key),
		oldValue: events.oldValue,
		newValue: events.newValue
	};
}
function formatMutationType(type) {
	switch (type) {
		case MutationType.direct: return "mutation";
		case MutationType.patchFunction: return "$patch";
		case MutationType.patchObject: return "$patch";
		default: return "unknown";
	}
}
var isTimelineActive = true;
var componentStateTypes = [];
var MUTATIONS_LAYER_ID = "pinia:mutations";
var INSPECTOR_ID = "pinia";
var { assign: assign$1 } = Object;
/**
* Gets the displayed name of a store in devtools
*
* @param id - id of the store
* @returns a formatted string
*/
var getStoreType = (id) => "🍍 " + id;
/**
* Add the pinia plugin without any store. Allows displaying a Pinia plugin tab
* as soon as it is added to the application.
*
* @param app - Vue application
* @param pinia - pinia instance
*/
function registerPiniaDevtools(app, pinia) {
	setupDevtoolsPlugin({
		id: "dev.esm.pinia",
		label: "Pinia 🍍",
		logo: "https://pinia.vuejs.org/logo.svg",
		packageName: "pinia",
		homepage: "https://pinia.vuejs.org",
		componentStateTypes,
		app
	}, (api) => {
		if (typeof api.now !== "function") toastMessage("You seem to be using an outdated version of Vue Devtools. Are you still using the Beta release instead of the stable one? You can find the links at https://devtools.vuejs.org/guide/installation.html.");
		api.addTimelineLayer({
			id: MUTATIONS_LAYER_ID,
			label: `Pinia 🍍`,
			color: 15064968
		});
		api.addInspector({
			id: INSPECTOR_ID,
			label: "Pinia 🍍",
			icon: "storage",
			treeFilterPlaceholder: "Search stores",
			actions: [
				{
					icon: "content_copy",
					action: () => {
						actionGlobalCopyState(pinia);
					},
					tooltip: "Serialize and copy the state"
				},
				{
					icon: "content_paste",
					action: async () => {
						await actionGlobalPasteState(pinia);
						api.sendInspectorTree(INSPECTOR_ID);
						api.sendInspectorState(INSPECTOR_ID);
					},
					tooltip: "Replace the state with the content of your clipboard"
				},
				{
					icon: "save",
					action: () => {
						actionGlobalSaveState(pinia);
					},
					tooltip: "Save the state as a JSON file"
				},
				{
					icon: "folder_open",
					action: async () => {
						await actionGlobalOpenStateFile(pinia);
						api.sendInspectorTree(INSPECTOR_ID);
						api.sendInspectorState(INSPECTOR_ID);
					},
					tooltip: "Import the state from a JSON file"
				}
			],
			nodeActions: [{
				icon: "restore",
				tooltip: "Reset the state (with \"$reset\")",
				action: (nodeId) => {
					const store = pinia._s.get(nodeId);
					if (!store) toastMessage(`Cannot reset "${nodeId}" store because it wasn't found.`, "warn");
					else if (typeof store.$reset !== "function") toastMessage(`Cannot reset "${nodeId}" store because it doesn't have a "$reset" method implemented.`, "warn");
					else {
						store.$reset();
						toastMessage(`Store "${nodeId}" reset.`);
					}
				}
			}]
		});
		api.on.inspectComponent((payload, ctx) => {
			const proxy = payload.componentInstance && payload.componentInstance.proxy;
			if (proxy && proxy._pStores) {
				const piniaStores = payload.componentInstance.proxy._pStores;
				Object.values(piniaStores).forEach((store) => {
					payload.instanceData.state.push({
						type: getStoreType(store.$id),
						key: "state",
						editable: true,
						value: store._isOptionsAPI ? { _custom: {
							value: /* @__PURE__ */ toRaw(store.$state),
							actions: [{
								icon: "restore",
								tooltip: "Reset the state of this store",
								action: () => store.$reset()
							}]
						} } : Object.keys(store.$state).reduce((state, key) => {
							state[key] = store.$state[key];
							return state;
						}, {})
					});
					if (store._getters && store._getters.length) payload.instanceData.state.push({
						type: getStoreType(store.$id),
						key: "getters",
						editable: false,
						value: store._getters.reduce((getters, key) => {
							try {
								getters[key] = store[key];
							} catch (error) {
								getters[key] = error;
							}
							return getters;
						}, {})
					});
				});
			}
		});
		api.on.getInspectorTree((payload) => {
			if (payload.app === app && payload.inspectorId === INSPECTOR_ID) {
				let stores = [pinia];
				stores = stores.concat(Array.from(pinia._s.values()));
				payload.rootNodes = (payload.filter ? stores.filter((store) => "$id" in store ? store.$id.toLowerCase().includes(payload.filter.toLowerCase()) : PINIA_ROOT_LABEL.toLowerCase().includes(payload.filter.toLowerCase())) : stores).map(formatStoreForInspectorTree);
			}
		});
		globalThis.$pinia = pinia;
		api.on.getInspectorState((payload) => {
			if (payload.app === app && payload.inspectorId === INSPECTOR_ID) {
				const inspectedStore = payload.nodeId === PINIA_ROOT_ID ? pinia : pinia._s.get(payload.nodeId);
				if (!inspectedStore) return;
				if (inspectedStore) {
					if (payload.nodeId !== PINIA_ROOT_ID) globalThis.$store = /* @__PURE__ */ toRaw(inspectedStore);
					payload.state = formatStoreForInspectorState(inspectedStore);
				}
			}
		});
		api.on.editInspectorState((payload, ctx) => {
			if (payload.app === app && payload.inspectorId === INSPECTOR_ID) {
				const inspectedStore = payload.nodeId === PINIA_ROOT_ID ? pinia : pinia._s.get(payload.nodeId);
				if (!inspectedStore) return toastMessage(`store "${payload.nodeId}" not found`, "error");
				const { path } = payload;
				if (!isPinia(inspectedStore)) {
					if (path.length !== 1 || !inspectedStore._customProperties.has(path[0]) || path[0] in inspectedStore.$state) path.unshift("$state");
				} else path.unshift("state");
				isTimelineActive = false;
				payload.set(inspectedStore, path, payload.state.value);
				isTimelineActive = true;
			}
		});
		api.on.editComponentState((payload) => {
			if (payload.type.startsWith("🍍")) {
				const storeId = payload.type.replace(/^🍍\s*/, "");
				const store = pinia._s.get(storeId);
				if (!store) return toastMessage(`store "${storeId}" not found`, "error");
				const { path } = payload;
				if (path[0] !== "state") return toastMessage(`Invalid path for store "${storeId}":\n${path}\nOnly state can be modified.`);
				path[0] = "$state";
				isTimelineActive = false;
				payload.set(store, path, payload.state.value);
				isTimelineActive = true;
			}
		});
	});
}
function addStoreToDevtools(app, store) {
	if (!componentStateTypes.includes(getStoreType(store.$id))) componentStateTypes.push(getStoreType(store.$id));
	setupDevtoolsPlugin({
		id: "dev.esm.pinia",
		label: "Pinia 🍍",
		logo: "https://pinia.vuejs.org/logo.svg",
		packageName: "pinia",
		homepage: "https://pinia.vuejs.org",
		componentStateTypes,
		app,
		settings: { logStoreChanges: {
			label: "Notify about new/deleted stores",
			type: "boolean",
			defaultValue: true
		} }
	}, (api) => {
		const now = typeof api.now === "function" ? api.now.bind(api) : Date.now;
		store.$onAction(({ after, onError, name, args }) => {
			const groupId = runningActionId++;
			api.addTimelineEvent({
				layerId: MUTATIONS_LAYER_ID,
				event: {
					time: now(),
					title: "🛫 " + name,
					subtitle: "start",
					data: {
						store: formatDisplay(store.$id),
						action: formatDisplay(name),
						args
					},
					groupId
				}
			});
			after((result) => {
				activeAction = void 0;
				api.addTimelineEvent({
					layerId: MUTATIONS_LAYER_ID,
					event: {
						time: now(),
						title: "🛬 " + name,
						subtitle: "end",
						data: {
							store: formatDisplay(store.$id),
							action: formatDisplay(name),
							args,
							result
						},
						groupId
					}
				});
			});
			onError((error) => {
				activeAction = void 0;
				api.addTimelineEvent({
					layerId: MUTATIONS_LAYER_ID,
					event: {
						time: now(),
						logType: "error",
						title: "💥 " + name,
						subtitle: "end",
						data: {
							store: formatDisplay(store.$id),
							action: formatDisplay(name),
							args,
							error
						},
						groupId
					}
				});
			});
		}, true);
		store._customProperties.forEach((name) => {
			watch(() => unref(store[name]), (newValue, oldValue) => {
				api.notifyComponentUpdate();
				api.sendInspectorState(INSPECTOR_ID);
				if (isTimelineActive) api.addTimelineEvent({
					layerId: MUTATIONS_LAYER_ID,
					event: {
						time: now(),
						title: "Change",
						subtitle: name,
						data: {
							newValue,
							oldValue
						},
						groupId: activeAction
					}
				});
			}, { deep: true });
		});
		store.$subscribe(({ events, type }, state) => {
			api.notifyComponentUpdate();
			api.sendInspectorState(INSPECTOR_ID);
			if (!isTimelineActive) return;
			const eventData = {
				time: now(),
				title: formatMutationType(type),
				data: assign$1({ store: formatDisplay(store.$id) }, formatEventData(events)),
				groupId: activeAction
			};
			if (type === MutationType.patchFunction) eventData.subtitle = "⤵️";
			else if (type === MutationType.patchObject) eventData.subtitle = "🧩";
			else if (events && !Array.isArray(events)) eventData.subtitle = events.type;
			if (events) eventData.data["rawEvent(s)"] = { _custom: {
				display: "DebuggerEvent",
				type: "object",
				tooltip: "raw DebuggerEvent[]",
				value: events
			} };
			api.addTimelineEvent({
				layerId: MUTATIONS_LAYER_ID,
				event: eventData
			});
		}, {
			detached: true,
			flush: "sync"
		});
		const hotUpdate = store._hotUpdate;
		store._hotUpdate = markRaw((newStore) => {
			hotUpdate(newStore);
			api.addTimelineEvent({
				layerId: MUTATIONS_LAYER_ID,
				event: {
					time: now(),
					title: "🔥 " + store.$id,
					subtitle: "HMR update",
					data: {
						store: formatDisplay(store.$id),
						info: formatDisplay(`HMR update`)
					}
				}
			});
			api.notifyComponentUpdate();
			api.sendInspectorTree(INSPECTOR_ID);
			api.sendInspectorState(INSPECTOR_ID);
		});
		const { $dispose } = store;
		store.$dispose = () => {
			$dispose();
			api.notifyComponentUpdate();
			api.sendInspectorTree(INSPECTOR_ID);
			api.sendInspectorState(INSPECTOR_ID);
			api.getSettings().logStoreChanges && toastMessage(`Disposed "${store.$id}" store 🗑`);
		};
		api.notifyComponentUpdate();
		api.sendInspectorTree(INSPECTOR_ID);
		api.sendInspectorState(INSPECTOR_ID);
		api.getSettings().logStoreChanges && toastMessage(`"${store.$id}" store installed 🆕`);
	});
}
var runningActionId = 0;
var activeAction;
/**
* Patches a store to enable action grouping in devtools by wrapping the store with a Proxy that is passed as the
* context of all actions, allowing us to set `runningAction` on each access and effectively associating any state
* mutation to the action.
*
* @param store - store to patch
* @param actionNames - list of actionst to patch
*/
function patchActionForGrouping(store, actionNames, wrapWithProxy) {
	const actions = actionNames.reduce((storeActions, actionName) => {
		storeActions[actionName] = (/* @__PURE__ */ toRaw(store))[actionName];
		return storeActions;
	}, {});
	for (const actionName in actions) store[actionName] = function() {
		const _actionId = runningActionId;
		const trackedStore = wrapWithProxy ? new Proxy(store, {
			get(...args) {
				activeAction = _actionId;
				return Reflect.get(...args);
			},
			set(...args) {
				activeAction = _actionId;
				return Reflect.set(...args);
			}
		}) : store;
		activeAction = _actionId;
		const retValue = actions[actionName].apply(trackedStore, arguments);
		activeAction = void 0;
		return retValue;
	};
}
/**
* pinia.use(devtoolsPlugin)
*/
function devtoolsPlugin({ app, store, options }) {
	if (store.$id.startsWith("__hot:")) return;
	store._isOptionsAPI = !!options.state;
	if (!store._p._testing) {
		patchActionForGrouping(store, Object.keys(options.actions), store._isOptionsAPI);
		const originalHotUpdate = store._hotUpdate;
		(/* @__PURE__ */ toRaw(store))._hotUpdate = function(newStore) {
			originalHotUpdate.apply(this, arguments);
			patchActionForGrouping(store, Object.keys(newStore._hmrPayload.actions), !!store._isOptionsAPI);
		};
	}
	addStoreToDevtools(app, store);
}
/**
* Creates a Pinia instance to be used by the application
*/
function createPinia() {
	const scope = effectScope(true);
	const state = scope.run(() => /* @__PURE__ */ ref({}));
	let _p = [];
	let toBeInstalled = [];
	const pinia = markRaw({
		install(app) {
			setActivePinia(pinia);
			pinia._a = app;
			app.provide(piniaSymbol, pinia);
			app.config.globalProperties.$pinia = pinia;
			/* istanbul ignore else */
			if ((process.env.NODE_ENV !== "production" || typeof __VUE_PROD_DEVTOOLS__ !== "undefined" && __VUE_PROD_DEVTOOLS__) && !(process.env.NODE_ENV === "test") && IS_CLIENT) registerPiniaDevtools(app, pinia);
			toBeInstalled.forEach((plugin) => _p.push(plugin));
			toBeInstalled = [];
		},
		use(plugin) {
			if (!this._a && true) toBeInstalled.push(plugin);
			else _p.push(plugin);
			return this;
		},
		_p,
		_a: null,
		_e: scope,
		_s: /* @__PURE__ */ new Map(),
		state
	});
	if ((process.env.NODE_ENV !== "production" || typeof __VUE_PROD_DEVTOOLS__ !== "undefined" && __VUE_PROD_DEVTOOLS__) && !(process.env.NODE_ENV === "test") && IS_CLIENT && typeof Proxy !== "undefined") pinia.use(devtoolsPlugin);
	return pinia;
}
/**
* Mutates in place `newState` with `oldState` to _hot update_ it. It will
* remove any key not existing in `newState` and recursively merge plain
* objects.
*
* @param newState - new state object to be patched
* @param oldState - old state that should be used to patch newState
* @returns - newState
*/
function patchObject(newState, oldState) {
	for (const key in oldState) {
		const subPatch = oldState[key];
		if (!(key in newState)) continue;
		const targetValue = newState[key];
		if (isPlainObject(targetValue) && isPlainObject(subPatch) && !/* @__PURE__ */ isRef(subPatch) && !/* @__PURE__ */ isReactive(subPatch)) newState[key] = patchObject(targetValue, subPatch);
		else newState[key] = subPatch;
	}
	return newState;
}
var noop = () => {};
function addSubscription(subscriptions, callback, detached, onCleanup = noop) {
	subscriptions.push(callback);
	const removeSubscription = () => {
		const idx = subscriptions.indexOf(callback);
		if (idx > -1) {
			subscriptions.splice(idx, 1);
			onCleanup();
		}
	};
	if (!detached && getCurrentScope()) onScopeDispose(removeSubscription);
	return removeSubscription;
}
function triggerSubscriptions(subscriptions, ...args) {
	subscriptions.slice().forEach((callback) => {
		callback(...args);
	});
}
var fallbackRunWithContext = (fn) => fn();
/**
* Marks a function as an action for `$onAction`
* @internal
*/
var ACTION_MARKER = Symbol();
/**
* Action name symbol. Allows to add a name to an action after defining it
* @internal
*/
var ACTION_NAME = Symbol();
function mergeReactiveObjects(target, patchToApply) {
	if (target instanceof Map && patchToApply instanceof Map) patchToApply.forEach((value, key) => target.set(key, value));
	else if (target instanceof Set && patchToApply instanceof Set) patchToApply.forEach(target.add, target);
	for (const key in patchToApply) {
		if (!patchToApply.hasOwnProperty(key)) continue;
		const subPatch = patchToApply[key];
		const targetValue = target[key];
		if (isPlainObject(targetValue) && isPlainObject(subPatch) && target.hasOwnProperty(key) && !/* @__PURE__ */ isRef(subPatch) && !/* @__PURE__ */ isReactive(subPatch)) target[key] = mergeReactiveObjects(targetValue, subPatch);
		else target[key] = subPatch;
	}
	return target;
}
var skipHydrateSymbol = process.env.NODE_ENV !== "production" ? Symbol("pinia:skipHydration") : /* istanbul ignore next */ Symbol();
/**
* Returns whether a value should be hydrated
*
* @param obj - target variable
* @returns true if `obj` should be hydrated
*/
function shouldHydrate(obj) {
	return !isPlainObject(obj) || !obj.hasOwnProperty(skipHydrateSymbol);
}
var { assign } = Object;
function isComputed(o) {
	return !!(/* @__PURE__ */ isRef(o) && o.effect);
}
function createOptionsStore(id, options, pinia, hot) {
	const { state, actions, getters } = options;
	const initialState = pinia.state.value[id];
	let store;
	function setup() {
		if (!initialState && (!(process.env.NODE_ENV !== "production") || !hot)) pinia.state.value[id] = state ? state() : {};
		const localState = process.env.NODE_ENV !== "production" && hot ? /* @__PURE__ */ toRefs((/* @__PURE__ */ ref(state ? state() : {})).value) : /* @__PURE__ */ toRefs(pinia.state.value[id]);
		return assign(localState, actions, Object.keys(getters || {}).reduce((computedGetters, name) => {
			if (process.env.NODE_ENV !== "production" && name in localState) console.warn(`[🍍]: A getter cannot have the same name as another state property. Rename one of them. Found with "${name}" in store "${id}".`);
			computedGetters[name] = markRaw(computed(() => {
				setActivePinia(pinia);
				const store = pinia._s.get(id);
				return getters[name].call(store, store);
			}));
			return computedGetters;
		}, {}));
	}
	store = createSetupStore(id, setup, options, pinia, hot, true);
	return store;
}
function createSetupStore($id, setup, options = {}, pinia, hot, isOptionsStore) {
	let scope;
	const optionsForPlugin = assign({ actions: {} }, options);
	/* istanbul ignore if */
	if (process.env.NODE_ENV !== "production" && !pinia._e.active) throw new Error("Pinia destroyed");
	const $subscribeOptions = { deep: true };
	/* istanbul ignore else */
	if (process.env.NODE_ENV !== "production" && true) $subscribeOptions.onTrigger = (event) => {
		/* istanbul ignore else */
		if (isListening) debuggerEvents = event;
		else if (isListening == false && !store._hotUpdating)
 /* istanbul ignore else */
		if (Array.isArray(debuggerEvents)) debuggerEvents.push(event);
		else console.error("🍍 debuggerEvents should be an array. This is most likely an internal Pinia bug.");
	};
	let isListening;
	let isSyncListening;
	let subscriptions = [];
	let actionSubscriptions = [];
	let debuggerEvents;
	const initialState = pinia.state.value[$id];
	if (!isOptionsStore && !initialState && (!(process.env.NODE_ENV !== "production") || !hot)) pinia.state.value[$id] = {};
	const hotState = /* @__PURE__ */ ref({});
	let activeListener;
	function $patch(partialStateOrMutator) {
		let subscriptionMutation;
		isListening = isSyncListening = false;
		/* istanbul ignore else */
		if (process.env.NODE_ENV !== "production") debuggerEvents = [];
		if (typeof partialStateOrMutator === "function") {
			partialStateOrMutator(pinia.state.value[$id]);
			subscriptionMutation = {
				type: MutationType.patchFunction,
				storeId: $id,
				events: debuggerEvents
			};
		} else {
			mergeReactiveObjects(pinia.state.value[$id], partialStateOrMutator);
			subscriptionMutation = {
				type: MutationType.patchObject,
				payload: partialStateOrMutator,
				storeId: $id,
				events: debuggerEvents
			};
		}
		const myListenerId = activeListener = Symbol();
		nextTick().then(() => {
			if (activeListener === myListenerId) isListening = true;
		});
		isSyncListening = true;
		triggerSubscriptions(subscriptions, subscriptionMutation, pinia.state.value[$id]);
	}
	const $reset = isOptionsStore ? function $reset() {
		const { state } = options;
		const newState = state ? state() : {};
		this.$patch(($state) => {
			assign($state, newState);
		});
	} : process.env.NODE_ENV !== "production" ? () => {
		throw new Error(`🍍: Store "${$id}" is built using the setup syntax and does not implement $reset().`);
	} : noop;
	function $dispose() {
		scope.stop();
		subscriptions = [];
		actionSubscriptions = [];
		pinia._s.delete($id);
	}
	/**
	* Helper that wraps function so it can be tracked with $onAction
	* @param fn - action to wrap
	* @param name - name of the action
	*/
	const action = (fn, name = "") => {
		if (ACTION_MARKER in fn) {
			fn[ACTION_NAME] = name;
			return fn;
		}
		const wrappedAction = function() {
			setActivePinia(pinia);
			const args = Array.from(arguments);
			const afterCallbackList = [];
			const onErrorCallbackList = [];
			function after(callback) {
				afterCallbackList.push(callback);
			}
			function onError(callback) {
				onErrorCallbackList.push(callback);
			}
			triggerSubscriptions(actionSubscriptions, {
				args,
				name: wrappedAction[ACTION_NAME],
				store,
				after,
				onError
			});
			let ret;
			try {
				ret = fn.apply(this && this.$id === $id ? this : store, args);
			} catch (error) {
				triggerSubscriptions(onErrorCallbackList, error);
				throw error;
			}
			if (ret instanceof Promise) return ret.then((value) => {
				triggerSubscriptions(afterCallbackList, value);
				return value;
			}).catch((error) => {
				triggerSubscriptions(onErrorCallbackList, error);
				return Promise.reject(error);
			});
			triggerSubscriptions(afterCallbackList, ret);
			return ret;
		};
		wrappedAction[ACTION_MARKER] = true;
		wrappedAction[ACTION_NAME] = name;
		return wrappedAction;
	};
	const _hmrPayload = /* @__PURE__ */ markRaw({
		actions: {},
		getters: {},
		state: [],
		hotState
	});
	const partialStore = {
		_p: pinia,
		$id,
		$onAction: addSubscription.bind(null, actionSubscriptions),
		$patch,
		$reset,
		$subscribe(callback, options = {}) {
			const removeSubscription = addSubscription(subscriptions, callback, options.detached, () => stopWatcher());
			const stopWatcher = scope.run(() => watch(() => pinia.state.value[$id], (state) => {
				if (options.flush === "sync" ? isSyncListening : isListening) callback({
					storeId: $id,
					type: MutationType.direct,
					events: debuggerEvents
				}, state);
			}, assign({}, $subscribeOptions, options)));
			return removeSubscription;
		},
		$dispose
	};
	const store = /* @__PURE__ */ reactive(process.env.NODE_ENV !== "production" || (process.env.NODE_ENV !== "production" || typeof __VUE_PROD_DEVTOOLS__ !== "undefined" && __VUE_PROD_DEVTOOLS__) && !(process.env.NODE_ENV === "test") && IS_CLIENT ? assign({
		_hmrPayload,
		_customProperties: markRaw(/* @__PURE__ */ new Set())
	}, partialStore) : partialStore);
	pinia._s.set($id, store);
	const setupStore = (pinia._a && pinia._a.runWithContext || fallbackRunWithContext)(() => pinia._e.run(() => (scope = effectScope()).run(() => setup({ action }))));
	for (const key in setupStore) {
		const prop = setupStore[key];
		if (/* @__PURE__ */ isRef(prop) && !isComputed(prop) || /* @__PURE__ */ isReactive(prop)) {
			if (process.env.NODE_ENV !== "production" && hot) set(hotState.value, key, /* @__PURE__ */ toRef(setupStore, key));
			else if (!isOptionsStore) {
				if (initialState && shouldHydrate(prop)) if (/* @__PURE__ */ isRef(prop)) prop.value = initialState[key];
				else mergeReactiveObjects(prop, initialState[key]);
				pinia.state.value[$id][key] = prop;
			}
			/* istanbul ignore else */
			if (process.env.NODE_ENV !== "production") _hmrPayload.state.push(key);
		} else if (typeof prop === "function") {
			setupStore[key] = process.env.NODE_ENV !== "production" && hot ? prop : action(prop, key);
			/* istanbul ignore else */
			if (process.env.NODE_ENV !== "production") _hmrPayload.actions[key] = prop;
			optionsForPlugin.actions[key] = prop;
		} else if (process.env.NODE_ENV !== "production") {
			if (isComputed(prop)) {
				_hmrPayload.getters[key] = isOptionsStore ? options.getters[key] : prop;
				if (IS_CLIENT) (setupStore._getters || (setupStore._getters = markRaw([]))).push(key);
			}
		}
	}
	assign(store, setupStore);
	assign(/* @__PURE__ */ toRaw(store), setupStore);
	Object.defineProperty(store, "$state", {
		get: () => process.env.NODE_ENV !== "production" && hot ? hotState.value : pinia.state.value[$id],
		set: (state) => {
			/* istanbul ignore if */
			if (process.env.NODE_ENV !== "production" && hot) throw new Error("cannot set hotState");
			$patch(($state) => {
				assign($state, state);
			});
		}
	});
	/* istanbul ignore else */
	if (process.env.NODE_ENV !== "production") store._hotUpdate = markRaw((newStore) => {
		store._hotUpdating = true;
		newStore._hmrPayload.state.forEach((stateKey) => {
			if (stateKey in store.$state) {
				const newStateTarget = newStore.$state[stateKey];
				const oldStateSource = store.$state[stateKey];
				if (typeof newStateTarget === "object" && isPlainObject(newStateTarget) && isPlainObject(oldStateSource)) patchObject(newStateTarget, oldStateSource);
				else newStore.$state[stateKey] = oldStateSource;
			}
			set(store, stateKey, /* @__PURE__ */ toRef(newStore.$state, stateKey));
		});
		Object.keys(store.$state).forEach((stateKey) => {
			if (!(stateKey in newStore.$state)) del(store, stateKey);
		});
		isListening = false;
		isSyncListening = false;
		pinia.state.value[$id] = /* @__PURE__ */ toRef(newStore._hmrPayload, "hotState");
		isSyncListening = true;
		nextTick().then(() => {
			isListening = true;
		});
		for (const actionName in newStore._hmrPayload.actions) {
			const actionFn = newStore[actionName];
			set(store, actionName, action(actionFn, actionName));
		}
		for (const getterName in newStore._hmrPayload.getters) {
			const getter = newStore._hmrPayload.getters[getterName];
			set(store, getterName, isOptionsStore ? computed(() => {
				setActivePinia(pinia);
				return getter.call(store, store);
			}) : getter);
		}
		Object.keys(store._hmrPayload.getters).forEach((key) => {
			if (!(key in newStore._hmrPayload.getters)) del(store, key);
		});
		Object.keys(store._hmrPayload.actions).forEach((key) => {
			if (!(key in newStore._hmrPayload.actions)) del(store, key);
		});
		store._hmrPayload = newStore._hmrPayload;
		store._getters = newStore._getters;
		store._hotUpdating = false;
	});
	if ((process.env.NODE_ENV !== "production" || typeof __VUE_PROD_DEVTOOLS__ !== "undefined" && __VUE_PROD_DEVTOOLS__) && !(process.env.NODE_ENV === "test") && IS_CLIENT) {
		const nonEnumerable = {
			writable: true,
			configurable: true,
			enumerable: false
		};
		[
			"_p",
			"_hmrPayload",
			"_getters",
			"_customProperties"
		].forEach((p) => {
			Object.defineProperty(store, p, assign({ value: store[p] }, nonEnumerable));
		});
	}
	pinia._p.forEach((extender) => {
		/* istanbul ignore else */
		if ((process.env.NODE_ENV !== "production" || typeof __VUE_PROD_DEVTOOLS__ !== "undefined" && __VUE_PROD_DEVTOOLS__) && !(process.env.NODE_ENV === "test") && IS_CLIENT) {
			const extensions = scope.run(() => extender({
				store,
				app: pinia._a,
				pinia,
				options: optionsForPlugin
			}));
			Object.keys(extensions || {}).forEach((key) => store._customProperties.add(key));
			assign(store, extensions);
		} else assign(store, scope.run(() => extender({
			store,
			app: pinia._a,
			pinia,
			options: optionsForPlugin
		})));
	});
	if (process.env.NODE_ENV !== "production" && store.$state && typeof store.$state === "object" && typeof store.$state.constructor === "function" && !store.$state.constructor.toString().includes("[native code]")) console.warn(`[🍍]: The "state" must be a plain object. It cannot be
	state: () => new MyClass()
Found in store "${store.$id}".`);
	if (initialState && isOptionsStore && options.hydrate) options.hydrate(store.$state, initialState);
	isListening = true;
	isSyncListening = true;
	return store;
}
/*! #__NO_SIDE_EFFECTS__ */
function defineStore(idOrOptions, setup, setupOptions) {
	let id;
	let options;
	const isSetupStore = typeof setup === "function";
	if (typeof idOrOptions === "string") {
		id = idOrOptions;
		options = isSetupStore ? setupOptions : setup;
	} else {
		options = idOrOptions;
		id = idOrOptions.id;
		if (process.env.NODE_ENV !== "production" && typeof id !== "string") throw new Error(`[🍍]: "defineStore()" must be passed a store id as its first argument.`);
	}
	function useStore(pinia, hot) {
		const hasContext = hasInjectionContext();
		pinia = (process.env.NODE_ENV === "test" && activePinia && activePinia._testing ? null : pinia) || (hasContext ? inject(piniaSymbol, null) : null);
		if (pinia) setActivePinia(pinia);
		if (process.env.NODE_ENV !== "production" && !activePinia) throw new Error("[🍍]: \"getActivePinia()\" was called but there was no active Pinia. Are you trying to use a store before calling \"app.use(pinia)\"?\nSee https://pinia.vuejs.org/core-concepts/outside-component-usage.html for help.\nThis will fail in production.");
		pinia = activePinia;
		if (!pinia._s.has(id)) {
			if (isSetupStore) createSetupStore(id, setup, options, pinia);
			else createOptionsStore(id, options, pinia);
			/* istanbul ignore else */
			if (process.env.NODE_ENV !== "production") useStore._pinia = pinia;
		}
		const store = pinia._s.get(id);
		if (process.env.NODE_ENV !== "production" && hot) {
			const hotId = "__hot:" + id;
			const newStore = isSetupStore ? createSetupStore(hotId, setup, options, pinia, true) : createOptionsStore(hotId, assign({}, options), pinia, true);
			hot._hotUpdate(newStore);
			delete pinia.state.value[hotId];
			pinia._s.delete(hotId);
		}
		if (process.env.NODE_ENV !== "production" && IS_CLIENT) {
			const currentInstance = getCurrentInstance();
			if (currentInstance && currentInstance.proxy && !hot) {
				const vm = currentInstance.proxy;
				const cache = "_pStores" in vm ? vm._pStores : vm._pStores = {};
				cache[id] = store;
			}
		}
		return store;
	}
	useStore.$id = id;
	return useStore;
}
//#endregion
//#region test/sync/stubs/projectApi.ts
/** Controllable backend answers for the headless sync tests. */
var mock = {
	state: {
		sequence: 10,
		fileSources: [],
		folders: [],
		propertyGroups: [],
		properties: [],
		tags: []
	},
	rows: {
		content: {
			ids: [],
			hashes: []
		},
		file: {
			ids: [],
			folderIds: [],
			contentIds: [],
			names: [],
			createdAt: []
		},
		instance: {
			ids: [],
			offsets: [0],
			contentIds: []
		},
		subcontent: {
			ids: [],
			parentIds: [],
			boxes: [],
			polygons: [],
			infos: []
		}
	},
	deltas: []
};
function resetMock() {
	mock.state = {
		sequence: 10,
		fileSources: [],
		folders: [],
		propertyGroups: [],
		properties: [],
		tags: []
	};
	mock.rows = {
		content: {
			ids: [],
			hashes: []
		},
		file: {
			ids: [],
			folderIds: [],
			contentIds: [],
			names: [],
			createdAt: []
		},
		instance: {
			ids: [],
			offsets: [0],
			contentIds: []
		},
		subcontent: {
			ids: [],
			parentIds: [],
			boxes: [],
			polygons: [],
			infos: []
		}
	};
	mock.deltas = [];
}
async function apiGetState() {
	return mock.state;
}
async function apiGetDelta(_since) {
	return mock.deltas.shift() ?? {
		reset: false,
		sequence: mock.state.sequence,
		rows: {},
		deleted: {},
		values: []
	};
}
function apiStreamRows(kind, onCount, onPart) {
	const rows = mock.rows[kind];
	onCount(rows.ids.length);
	if (rows.ids.length) onPart(rows);
	return Promise.resolve();
}
function apiStreamColumn(_propertyId, onCount, _onPart) {
	onCount(0);
	return Promise.resolve();
}
async function apiGetRowCounts() {
	return {
		instances: 0,
		contents: 0,
		subcontents: 0,
		files: 0,
		contentsWithInstance: 0
	};
}
async function apiGetTagCounts() {
	return [];
}
async function apiGetFolderCounts() {
	return {};
}
async function apiGetUIData() {
	return {};
}
async function apiSetUIData() {}
async function apiGetHistory() {
	return {
		undo: [],
		redo: []
	};
}
async function apiCommit() {
	return {
		commitId: 1,
		sequence: mock.state.sequence,
		ids: {}
	};
}
async function apiUndo() {}
async function apiRedo() {}
async function apiStartAction() {
	return {};
}
async function apiGetValues() {
	return [];
}
async function apiRunAction() {
	return {
		kind: "done",
		message: null,
		name: null
	};
}
function resultGroups() {
	return [];
}
var JobError = class extends Error {};
async function apiDismissFinishedJobs() {}
async function apiDismissJob(_id) {}
async function apiGetJobs() {
	return [];
}
async function apiGetPluginsInfo() {
	return [];
}
async function apiSetPluginParams(_plugin, _params) {
	return [];
}
async function apiStartPlugin(_name) {
	return [];
}
async function apiStopJob(_id) {}
async function apiStopPlugin(_name) {
	return [];
}
//#endregion
//#region src/data/models/instance.ts
var deletedID = -999999999;
var deletedName = "Deleted";
//#endregion
//#region src/data/models/property.ts
function isReadonly(property) {
	return Boolean(property.systemKey) || Boolean(property.writer);
}
/**
* The fields of a row, shown and used like properties: what the project stores about the rows
* themselves (their id, the hash of an image, where its first file is). They are made here and
* have no property in the project, so their negative ids are never sent to the backend.
*/
var FieldId = /* @__PURE__ */ function(FieldId) {
	FieldId[FieldId["id"] = -1] = "id";
	FieldId[FieldId["hash"] = -2] = "hash";
	FieldId[FieldId["folder"] = -4] = "folder";
	FieldId[FieldId["name"] = -5] = "name";
	FieldId[FieldId["path"] = -6] = "path";
	FieldId[FieldId["createdAt"] = -7] = "createdAt";
	FieldId[FieldId["imageCount"] = -20] = "imageCount";
	return FieldId;
}({});
function isField(propertyId) {
	return propertyId in FieldId;
}
var PropertyType = /* @__PURE__ */ function(PropertyType) {
	PropertyType["multi_tags"] = "multi_tags";
	PropertyType["tag"] = "tag";
	PropertyType["string"] = "text";
	PropertyType["number"] = "number";
	PropertyType["date"] = "date";
	PropertyType["color"] = "color";
	PropertyType["url"] = "url";
	PropertyType["checkbox"] = "checkbox";
	PropertyType["path"] = "path";
	PropertyType["image_link"] = "image_link";
	PropertyType["_hash"] = "hash";
	PropertyType["_folders"] = "folder";
	PropertyType["_id"] = "id";
	return PropertyType;
}({});
var PropertyMode = /* @__PURE__ */ function(PropertyMode) {
	PropertyMode["content"] = "content";
	PropertyMode["instance"] = "instance";
	return PropertyMode;
}({});
/** The fields, as properties. */
var FIELDS = [
	{
		id: -1,
		name: "id",
		type: "id",
		mode: "content",
		systemKey: "id"
	},
	{
		id: -2,
		name: "hash",
		type: "hash",
		mode: "content",
		systemKey: "hash"
	},
	{
		id: -5,
		name: "name",
		type: "text",
		mode: "content",
		systemKey: "name"
	},
	{
		id: -4,
		name: "folder",
		type: "folder",
		mode: "content",
		systemKey: "folder"
	},
	{
		id: -6,
		name: "path",
		type: "path",
		mode: "content",
		systemKey: "path"
	},
	{
		id: -7,
		name: "created_at",
		type: "date",
		mode: "content",
		systemKey: "created_at"
	},
	{
		id: -20,
		name: "image_count",
		type: "number",
		mode: "instance",
		systemKey: "image_count"
	}
];
var PropertyGroupId = /* @__PURE__ */ function(PropertyGroupId) {
	PropertyGroupId[PropertyGroupId["DEFAULT"] = -1] = "DEFAULT";
	PropertyGroupId[PropertyGroupId["METADATA"] = -2] = "METADATA";
	return PropertyGroupId;
}({});
//#endregion
//#region src/data/models/notif.ts
var NotifType = /* @__PURE__ */ function(NotifType) {
	NotifType["DEBUG"] = "debug";
	NotifType["INFO"] = "info";
	NotifType["WARNING"] = "warning";
	NotifType["ERROR"] = "error";
	return NotifType;
}({});
//#endregion
//#region src/data/models/ui.ts
var DateUnit = /* @__PURE__ */ function(DateUnit) {
	DateUnit["Year"] = "Year";
	DateUnit["Month"] = "Month";
	DateUnit["Week"] = "Week";
	DateUnit["Day"] = "Day";
	DateUnit["Hour"] = "Hour";
	DateUnit["Minute"] = "Minute";
	DateUnit["Second"] = "Second";
	return DateUnit;
}({});
var DateUnitFactor = {
	["Year"]: 1,
	["Month"]: 1,
	["Week"]: 3600 * 24 * 7,
	["Day"]: 3600 * 24,
	["Hour"]: 3600,
	["Minute"]: 60,
	["Second"]: 1
};
var UIDataKeys = /* @__PURE__ */ function(UIDataKeys) {
	UIDataKeys["STATE"] = "uiState";
	UIDataKeys["LAYOUT"] = "layout";
	UIDataKeys["PROPERTY_ORDER"] = "propertyOrder";
	return UIDataKeys;
}({});
//#endregion
//#region src/data/lib/builders.ts
function propertyDefault(type) {
	switch (type) {
		case PropertyType.checkbox: return false;
		case PropertyType.color: return;
		case PropertyType.date: return;
		case PropertyType.number: return;
		case PropertyType.string:
		case PropertyType.image_link:
		case PropertyType.path:
		case PropertyType._hash:
		case PropertyType.url: return "";
		case PropertyType.multi_tags:
		case PropertyType.tag: return [];
		default: return "";
	}
}
function buildPropertyGroupOrder() {
	return {
		groups: {},
		properties: {}
	};
}
function objValues$1(obj) {
	return Object.keys(obj).map((key) => obj[key]);
}
//#endregion
//#region src/data/lib/tree.ts
function buildFolderNodes(folders) {
	let res = {};
	folders.forEach((f) => {
		f.children = [];
		res[f.id] = f;
	});
	let parentMap = {};
	folders.forEach((f) => {
		if (!f.parent) return;
		if (parentMap[f.parent] == void 0) parentMap[f.parent] = [];
		parentMap[f.parent].push(f);
	});
	Object.keys(parentMap).forEach((parentId) => {
		if (parentId == void 0) return;
		const parent = res[parentId];
		if (!parent) return;
		parentMap[parentId].forEach((f) => {
			parent.children.push(f);
		});
	});
	const reachable = /* @__PURE__ */ new Set();
	const visit = (f) => {
		if (reachable.has(f.id)) return;
		reachable.add(f.id);
		f.children.forEach(visit);
	};
	Object.values(res).forEach((f) => {
		if (f.parent == null) visit(f);
	});
	for (const id of Object.keys(res).map(Number)) if (!reachable.has(id)) delete res[id];
	return res;
}
function buildTagTree(tags) {
	const ids = Object.keys(tags).map(Number).filter((id) => tags[id]?.id !== deletedID);
	ids.sort((a, b) => a - b);
	for (const id of ids) {
		const tag = tags[id];
		tag.children = [];
		tag.effectiveParents = [];
		tag.ignoredParents = [];
	}
	const reaches = (from, target) => {
		const stack = [from];
		const seen = /* @__PURE__ */ new Set();
		while (stack.length) {
			const cur = stack.pop();
			if (cur === target) return true;
			if (seen.has(cur)) continue;
			seen.add(cur);
			const parents = tags[cur]?.effectiveParents;
			if (parents) stack.push(...parents);
		}
		return false;
	};
	for (const id of ids) {
		const tag = tags[id];
		const parents = [...new Set(tag.parents)].sort((a, b) => a - b);
		for (const parentId of parents) {
			if (parentId === id || parentId <= 0) continue;
			const parent = tags[parentId];
			if (!parent || parent.id === -999999999) continue;
			if (reaches(parentId, id)) {
				tag.ignoredParents.push(parentId);
				continue;
			}
			tag.effectiveParents.push(parentId);
			parent.children.push(id);
		}
	}
}
function wouldCreateTagCycle(tags, childId, parentId) {
	if (childId === parentId) return true;
	const stack = [childId];
	const seen = /* @__PURE__ */ new Set();
	while (stack.length) {
		const cur = stack.pop();
		if (cur === parentId) return true;
		if (seen.has(cur)) continue;
		seen.add(cur);
		const children = tags[cur]?.children;
		if (children) stack.push(...children);
	}
	return false;
}
//#endregion
//#region src/data/lib/columns.ts
function propertyKind(type) {
	if (type === PropertyType.number || type === PropertyType.date || type === PropertyType.color || type === PropertyType._id || type === PropertyType._folders) return "numeric";
	if (type === PropertyType.checkbox) return "bool";
	if (type === PropertyType.multi_tags || type === PropertyType.tag) return "tag";
	return "string";
}
function makeColumn(kind, size) {
	switch (kind) {
		case "numeric": {
			const data = new Float64Array(size);
			data.fill(NaN);
			return {
				kind,
				data
			};
		}
		case "bool": return {
			kind,
			data: new Uint8Array(size).fill(255)
		};
		case "string": return {
			kind,
			data: new Array(size).fill(null)
		};
		case "tag": return {
			kind,
			sparse: new Array(size).fill(null)
		};
	}
}
function growColumn(col, oldSize, newSize) {
	switch (col.kind) {
		case "numeric": {
			const data = new Float64Array(newSize).fill(NaN);
			data.set(col.data);
			return {
				kind: "numeric",
				data
			};
		}
		case "bool": {
			const data = new Uint8Array(newSize).fill(255);
			data.set(col.data);
			return {
				kind: "bool",
				data
			};
		}
		case "string": {
			const data = new Array(newSize).fill(null);
			for (let i = 0; i < oldSize; i++) data[i] = col.data[i];
			return {
				kind: "string",
				data
			};
		}
		case "tag": {
			const sparse = new Array(newSize).fill(null);
			for (let i = 0; i < oldSize; i++) sparse[i] = col.sparse[i];
			return {
				kind: "tag",
				sparse
			};
		}
	}
}
function buildCSR(sparse, count) {
	const offsets = new Int32Array(count + 1);
	let total = 0;
	for (let s = 0; s < count; s++) {
		total += sparse[s]?.length ?? 0;
		offsets[s + 1] = total;
	}
	const values = new Int32Array(total);
	let pos = 0;
	for (let s = 0; s < count; s++) {
		const tags = sparse[s];
		if (tags) for (const t of tags) values[pos++] = t;
	}
	return {
		offsets,
		values
	};
}
/**
* Drop deleted tag ids out of one tag column, in place. Returns the slots whose value changed.
*
* A tag delete is soft — the tag object is marked deleted so anything still holding its id can
* resolve a label — but the loaded column keeps the id, and a column that names a tag which no
* longer exists is wrong data: the tree keeps a group for it until something recomputes, and
* the group has no label to draw. Scrubbing here is what makes the stored value honest and
* gives the recompute the exact set of instances to run on.
*
* A slot left with no tags becomes null, the same "no value" a slot that never had one holds.
*/
function stripTagIds(sparse, count, drop) {
	if (!drop.size) return [];
	const changed = [];
	for (let s = 0; s < count; s++) {
		const tags = sparse[s];
		if (!tags?.length) continue;
		let hit = false;
		for (let i = 0; i < tags.length; i++) if (drop.has(tags[i])) {
			hit = true;
			break;
		}
		if (!hit) continue;
		const next = tags.filter((t) => !drop.has(t));
		sparse[s] = next.length ? next : null;
		changed.push(s);
	}
	return changed;
}
/** Slots of one tag column whose value names any of `tagIds`. Read only. */
function slotsWithTagIds(sparse, count, tagIds) {
	if (!tagIds.size) return [];
	const hits = [];
	for (let s = 0; s < count; s++) {
		const tags = sparse[s];
		if (!tags?.length) continue;
		for (let i = 0; i < tags.length; i++) if (tagIds.has(tags[i])) {
			hits.push(s);
			break;
		}
	}
	return hits;
}
/**
* What goes before the name of a file to make its path. An IIIF file name is already the full
* URL, so its prefix is empty. A folder with no path gets no prefix.
*/
function folderPathPrefixes(folders, sources) {
	const prefixes = /* @__PURE__ */ new Map();
	for (const key in folders) {
		const folder = folders[key];
		if (folder.sourceId != null && sources[folder.sourceId]?.dtype === "iiif") prefixes.set(folder.id, "");
		else if (folder.path != null) prefixes.set(folder.id, folder.path + "/");
	}
	return prefixes;
}
/** The value of a cell as the views use it: tags as a list, a date as an ISO text. */
function cellFromServer(type, value) {
	if (value == null) return void 0;
	if (type === PropertyType.tag) return [value];
	if (type === PropertyType.date) return new Date(value).toISOString();
	return value;
}
/** The value of a cell as the backend takes it. Null: no value. */
function cellToServer(type, value) {
	if (value == null || value === "") return null;
	if (type === PropertyType.tag) return (Array.isArray(value) ? value[0] : value) ?? null;
	if (type === PropertyType.multi_tags) return value.length ? value : null;
	if (type === PropertyType.date) return new Date(value).toISOString();
	if (type === PropertyType.checkbox) return Boolean(value);
	return value;
}
//#endregion
//#region node_modules/chroma-js/src/utils/limit.js
var { min: min$4, max: max$4 } = Math;
var limit_default = (x, low = 0, high = 1) => {
	return min$4(max$4(low, x), high);
};
//#endregion
//#region node_modules/chroma-js/src/utils/clip_rgb.js
var clip_rgb_default = (rgb) => {
	rgb._clipped = false;
	rgb._unclipped = rgb.slice(0);
	for (let i = 0; i <= 3; i++) if (i < 3) {
		if (rgb[i] < 0 || rgb[i] > 255) rgb._clipped = true;
		rgb[i] = limit_default(rgb[i], 0, 255);
	} else if (i === 3) rgb[i] = limit_default(rgb[i], 0, 1);
	return rgb;
};
//#endregion
//#region node_modules/chroma-js/src/utils/type.js
var classToType = {};
for (let name of [
	"Boolean",
	"Number",
	"String",
	"Function",
	"Array",
	"Date",
	"RegExp",
	"Undefined",
	"Null"
]) classToType[`[object ${name}]`] = name.toLowerCase();
function type_default(obj) {
	return classToType[Object.prototype.toString.call(obj)] || "object";
}
//#endregion
//#region node_modules/chroma-js/src/utils/unpack.js
var unpack_default = (args, keyOrder = null) => {
	if (args.length >= 3) return Array.prototype.slice.call(args);
	if (type_default(args[0]) == "object" && keyOrder) return keyOrder.split("").filter((k) => args[0][k] !== void 0).map((k) => args[0][k]);
	return args[0].slice(0);
};
//#endregion
//#region node_modules/chroma-js/src/utils/last.js
var last_default = (args) => {
	if (args.length < 2) return null;
	const l = args.length - 1;
	if (type_default(args[l]) == "string") return args[l].toLowerCase();
	return null;
};
//#endregion
//#region node_modules/chroma-js/src/utils/index.js
var { PI: PI$2, min: min$3, max: max$3 } = Math;
var rnd2 = (a) => Math.round(a * 100) / 100;
var rnd3 = (a) => Math.round(a * 100) / 100;
var TWOPI = PI$2 * 2;
var PITHIRD = PI$2 / 3;
var DEG2RAD = PI$2 / 180;
var RAD2DEG = 180 / PI$2;
/**
* Reverse the first three elements of an array
*
* @param {any[]} arr
* @returns {any[]}
*/
function reverse3(arr) {
	return [...arr.slice(0, 3).reverse(), ...arr.slice(3)];
}
//#endregion
//#region node_modules/chroma-js/src/io/input.js
var input_default = {
	format: {},
	autodetect: []
};
//#endregion
//#region node_modules/chroma-js/src/Color.js
var Color = class {
	constructor(...args) {
		const me = this;
		if (type_default(args[0]) === "object" && args[0].constructor && args[0].constructor === this.constructor) return args[0];
		let mode = last_default(args);
		let autodetect = false;
		if (!mode) {
			autodetect = true;
			if (!input_default.sorted) {
				input_default.autodetect = input_default.autodetect.sort((a, b) => b.p - a.p);
				input_default.sorted = true;
			}
			for (let chk of input_default.autodetect) {
				mode = chk.test(...args);
				if (mode) break;
			}
		}
		if (input_default.format[mode]) me._rgb = clip_rgb_default(input_default.format[mode].apply(null, autodetect ? args : args.slice(0, -1)));
		else throw new Error("unknown format: " + args);
		if (me._rgb.length === 3) me._rgb.push(1);
	}
	toString() {
		if (type_default(this.hex) == "function") return this.hex();
		return `[${this._rgb.join(",")}]`;
	}
};
//#endregion
//#region node_modules/chroma-js/src/version.js
var version = "3.2.0";
//#endregion
//#region node_modules/chroma-js/src/chroma.js
var chroma = (...args) => {
	return new Color(...args);
};
chroma.version = version;
//#endregion
//#region node_modules/chroma-js/src/colors/w3cx11.js
/**
X11 color names

http://www.w3.org/TR/css3-color/#svg-color
*/
var w3cx11 = {
	aliceblue: "#f0f8ff",
	antiquewhite: "#faebd7",
	aqua: "#00ffff",
	aquamarine: "#7fffd4",
	azure: "#f0ffff",
	beige: "#f5f5dc",
	bisque: "#ffe4c4",
	black: "#000000",
	blanchedalmond: "#ffebcd",
	blue: "#0000ff",
	blueviolet: "#8a2be2",
	brown: "#a52a2a",
	burlywood: "#deb887",
	cadetblue: "#5f9ea0",
	chartreuse: "#7fff00",
	chocolate: "#d2691e",
	coral: "#ff7f50",
	cornflowerblue: "#6495ed",
	cornsilk: "#fff8dc",
	crimson: "#dc143c",
	cyan: "#00ffff",
	darkblue: "#00008b",
	darkcyan: "#008b8b",
	darkgoldenrod: "#b8860b",
	darkgray: "#a9a9a9",
	darkgreen: "#006400",
	darkgrey: "#a9a9a9",
	darkkhaki: "#bdb76b",
	darkmagenta: "#8b008b",
	darkolivegreen: "#556b2f",
	darkorange: "#ff8c00",
	darkorchid: "#9932cc",
	darkred: "#8b0000",
	darksalmon: "#e9967a",
	darkseagreen: "#8fbc8f",
	darkslateblue: "#483d8b",
	darkslategray: "#2f4f4f",
	darkslategrey: "#2f4f4f",
	darkturquoise: "#00ced1",
	darkviolet: "#9400d3",
	deeppink: "#ff1493",
	deepskyblue: "#00bfff",
	dimgray: "#696969",
	dimgrey: "#696969",
	dodgerblue: "#1e90ff",
	firebrick: "#b22222",
	floralwhite: "#fffaf0",
	forestgreen: "#228b22",
	fuchsia: "#ff00ff",
	gainsboro: "#dcdcdc",
	ghostwhite: "#f8f8ff",
	gold: "#ffd700",
	goldenrod: "#daa520",
	gray: "#808080",
	green: "#008000",
	greenyellow: "#adff2f",
	grey: "#808080",
	honeydew: "#f0fff0",
	hotpink: "#ff69b4",
	indianred: "#cd5c5c",
	indigo: "#4b0082",
	ivory: "#fffff0",
	khaki: "#f0e68c",
	laserlemon: "#ffff54",
	lavender: "#e6e6fa",
	lavenderblush: "#fff0f5",
	lawngreen: "#7cfc00",
	lemonchiffon: "#fffacd",
	lightblue: "#add8e6",
	lightcoral: "#f08080",
	lightcyan: "#e0ffff",
	lightgoldenrod: "#fafad2",
	lightgoldenrodyellow: "#fafad2",
	lightgray: "#d3d3d3",
	lightgreen: "#90ee90",
	lightgrey: "#d3d3d3",
	lightpink: "#ffb6c1",
	lightsalmon: "#ffa07a",
	lightseagreen: "#20b2aa",
	lightskyblue: "#87cefa",
	lightslategray: "#778899",
	lightslategrey: "#778899",
	lightsteelblue: "#b0c4de",
	lightyellow: "#ffffe0",
	lime: "#00ff00",
	limegreen: "#32cd32",
	linen: "#faf0e6",
	magenta: "#ff00ff",
	maroon: "#800000",
	maroon2: "#7f0000",
	maroon3: "#b03060",
	mediumaquamarine: "#66cdaa",
	mediumblue: "#0000cd",
	mediumorchid: "#ba55d3",
	mediumpurple: "#9370db",
	mediumseagreen: "#3cb371",
	mediumslateblue: "#7b68ee",
	mediumspringgreen: "#00fa9a",
	mediumturquoise: "#48d1cc",
	mediumvioletred: "#c71585",
	midnightblue: "#191970",
	mintcream: "#f5fffa",
	mistyrose: "#ffe4e1",
	moccasin: "#ffe4b5",
	navajowhite: "#ffdead",
	navy: "#000080",
	oldlace: "#fdf5e6",
	olive: "#808000",
	olivedrab: "#6b8e23",
	orange: "#ffa500",
	orangered: "#ff4500",
	orchid: "#da70d6",
	palegoldenrod: "#eee8aa",
	palegreen: "#98fb98",
	paleturquoise: "#afeeee",
	palevioletred: "#db7093",
	papayawhip: "#ffefd5",
	peachpuff: "#ffdab9",
	peru: "#cd853f",
	pink: "#ffc0cb",
	plum: "#dda0dd",
	powderblue: "#b0e0e6",
	purple: "#800080",
	purple2: "#7f007f",
	purple3: "#a020f0",
	rebeccapurple: "#663399",
	red: "#ff0000",
	rosybrown: "#bc8f8f",
	royalblue: "#4169e1",
	saddlebrown: "#8b4513",
	salmon: "#fa8072",
	sandybrown: "#f4a460",
	seagreen: "#2e8b57",
	seashell: "#fff5ee",
	sienna: "#a0522d",
	silver: "#c0c0c0",
	skyblue: "#87ceeb",
	slateblue: "#6a5acd",
	slategray: "#708090",
	slategrey: "#708090",
	snow: "#fffafa",
	springgreen: "#00ff7f",
	steelblue: "#4682b4",
	tan: "#d2b48c",
	teal: "#008080",
	thistle: "#d8bfd8",
	tomato: "#ff6347",
	turquoise: "#40e0d0",
	violet: "#ee82ee",
	wheat: "#f5deb3",
	white: "#ffffff",
	whitesmoke: "#f5f5f5",
	yellow: "#ffff00",
	yellowgreen: "#9acd32"
};
//#endregion
//#region node_modules/chroma-js/src/io/hex/hex2rgb.js
var RE_HEX = /^#?([A-Fa-f0-9]{6}|[A-Fa-f0-9]{3})$/;
var RE_HEXA = /^#?([A-Fa-f0-9]{8}|[A-Fa-f0-9]{4})$/;
var hex2rgb = (hex) => {
	if (hex.match(RE_HEX)) {
		if (hex.length === 4 || hex.length === 7) hex = hex.substr(1);
		if (hex.length === 3) {
			hex = hex.split("");
			hex = hex[0] + hex[0] + hex[1] + hex[1] + hex[2] + hex[2];
		}
		const u = parseInt(hex, 16);
		return [
			u >> 16,
			u >> 8 & 255,
			u & 255,
			1
		];
	}
	if (hex.match(RE_HEXA)) {
		if (hex.length === 5 || hex.length === 9) hex = hex.substr(1);
		if (hex.length === 4) {
			hex = hex.split("");
			hex = hex[0] + hex[0] + hex[1] + hex[1] + hex[2] + hex[2] + hex[3] + hex[3];
		}
		const u = parseInt(hex, 16);
		return [
			u >> 24 & 255,
			u >> 16 & 255,
			u >> 8 & 255,
			Math.round((u & 255) / 255 * 100) / 100
		];
	}
	throw new Error(`unknown hex color: ${hex}`);
};
//#endregion
//#region node_modules/chroma-js/src/io/hex/rgb2hex.js
var { round: round$5 } = Math;
var rgb2hex = (...args) => {
	let [r, g, b, a] = unpack_default(args, "rgba");
	let mode = last_default(args) || "auto";
	if (a === void 0) a = 1;
	if (mode === "auto") mode = a < 1 ? "rgba" : "rgb";
	r = round$5(r);
	g = round$5(g);
	b = round$5(b);
	let str = "000000" + (r << 16 | g << 8 | b).toString(16);
	str = str.substr(str.length - 6);
	let hxa = "0" + round$5(a * 255).toString(16);
	hxa = hxa.substr(hxa.length - 2);
	switch (mode.toLowerCase()) {
		case "rgba": return `#${str}${hxa}`;
		case "argb": return `#${hxa}${str}`;
		default: return `#${str}`;
	}
};
//#endregion
//#region node_modules/chroma-js/src/io/named/index.js
Color.prototype.name = function() {
	const hex = rgb2hex(this._rgb, "rgb");
	for (let n of Object.keys(w3cx11)) if (w3cx11[n] === hex) return n.toLowerCase();
	return hex;
};
input_default.format.named = (name) => {
	name = name.toLowerCase();
	if (w3cx11[name]) return hex2rgb(w3cx11[name]);
	throw new Error("unknown color name: " + name);
};
input_default.autodetect.push({
	p: 5,
	test: (h, ...rest) => {
		if (!rest.length && type_default(h) === "string" && w3cx11[h.toLowerCase()]) return "named";
	}
});
//#endregion
//#region node_modules/chroma-js/src/ops/alpha.js
Color.prototype.alpha = function(a, mutate = false) {
	if (a !== void 0 && type_default(a) === "number") {
		if (mutate) {
			this._rgb[3] = a;
			return this;
		}
		return new Color([
			this._rgb[0],
			this._rgb[1],
			this._rgb[2],
			a
		], "rgb");
	}
	return this._rgb[3];
};
//#endregion
//#region node_modules/chroma-js/src/ops/clipped.js
Color.prototype.clipped = function() {
	return this._rgb._clipped || false;
};
//#endregion
//#region node_modules/chroma-js/src/io/lab/lab-constants.js
var labConstants = {
	Kn: 18,
	labWhitePoint: "d65",
	Xn: .95047,
	Yn: 1,
	Zn: 1.08883,
	t0: .137931034,
	t1: .206896552,
	t2: .12841855,
	t3: .008856452,
	kE: 216 / 24389,
	kKE: 8,
	kK: 24389 / 27,
	RefWhiteRGB: {
		X: .95047,
		Y: 1,
		Z: 1.08883
	},
	MtxRGB2XYZ: {
		m00: .4124564390896922,
		m01: .21267285140562253,
		m02: .0193338955823293,
		m10: .357576077643909,
		m11: .715152155287818,
		m12: .11919202588130297,
		m20: .18043748326639894,
		m21: .07217499330655958,
		m22: .9503040785363679
	},
	MtxXYZ2RGB: {
		m00: 3.2404541621141045,
		m01: -.9692660305051868,
		m02: .055643430959114726,
		m10: -1.5371385127977166,
		m11: 1.8760108454466942,
		m12: -.2040259135167538,
		m20: -.498531409556016,
		m21: .041556017530349834,
		m22: 1.0572251882231791
	},
	As: .9414285350000001,
	Bs: 1.040417467,
	Cs: 1.089532651,
	MtxAdaptMa: {
		m00: .8951,
		m01: -.7502,
		m02: .0389,
		m10: .2664,
		m11: 1.7135,
		m12: -.0685,
		m20: -.1614,
		m21: .0367,
		m22: 1.0296
	},
	MtxAdaptMaI: {
		m00: .9869929054667123,
		m01: .43230526972339456,
		m02: -.008528664575177328,
		m10: -.14705425642099013,
		m11: .5183602715367776,
		m12: .04004282165408487,
		m20: .15996265166373125,
		m21: .0492912282128556,
		m22: .9684866957875502
	}
};
var ILLUMINANTS = new Map([
	["a", [1.0985, .35585]],
	["b", [1.0985, .35585]],
	["c", [.98074, 1.18232]],
	["d50", [.96422, .82521]],
	["d55", [.95682, .92149]],
	["d65", [.95047, 1.08883]],
	["e", [
		1,
		1,
		1
	]],
	["f2", [.99186, .67393]],
	["f7", [.95041, 1.08747]],
	["f11", [1.00962, .6435]],
	["icc", [.96422, .82521]]
]);
function setLabWhitePoint(name) {
	const ill = ILLUMINANTS.get(String(name).toLowerCase());
	if (!ill) throw new Error("unknown Lab illuminant " + name);
	labConstants.labWhitePoint = name;
	labConstants.Xn = ill[0];
	labConstants.Zn = ill[1];
}
function getLabWhitePoint() {
	return labConstants.labWhitePoint;
}
//#endregion
//#region node_modules/chroma-js/src/io/lab/lab2rgb.js
var lab2rgb = (...args) => {
	args = unpack_default(args, "lab");
	const [L, a, b] = args;
	const [x, y, z] = lab2xyz(L, a, b);
	const [r, g, b_] = xyz2rgb(x, y, z);
	return [
		r,
		g,
		b_,
		args.length > 3 ? args[3] : 1
	];
};
var lab2xyz = (L, a, b) => {
	const { kE, kK, kKE, Xn, Yn, Zn } = labConstants;
	const fy = (L + 16) / 116;
	const fx = .002 * a + fy;
	const fz = fy - .005 * b;
	const fx3 = fx * fx * fx;
	const fz3 = fz * fz * fz;
	const xr = fx3 > kE ? fx3 : (116 * fx - 16) / kK;
	const yr = L > kKE ? Math.pow((L + 16) / 116, 3) : L / kK;
	const zr = fz3 > kE ? fz3 : (116 * fz - 16) / kK;
	return [
		xr * Xn,
		yr * Yn,
		zr * Zn
	];
};
var compand = (linear) => {
	const sign = Math.sign(linear);
	linear = Math.abs(linear);
	return (linear <= .0031308 ? linear * 12.92 : 1.055 * Math.pow(linear, 1 / 2.4) - .055) * sign;
};
var xyz2rgb = (x, y, z) => {
	const { MtxAdaptMa, MtxAdaptMaI, MtxXYZ2RGB, RefWhiteRGB, Xn, Yn, Zn } = labConstants;
	const As = Xn * MtxAdaptMa.m00 + Yn * MtxAdaptMa.m10 + Zn * MtxAdaptMa.m20;
	const Bs = Xn * MtxAdaptMa.m01 + Yn * MtxAdaptMa.m11 + Zn * MtxAdaptMa.m21;
	const Cs = Xn * MtxAdaptMa.m02 + Yn * MtxAdaptMa.m12 + Zn * MtxAdaptMa.m22;
	const Ad = RefWhiteRGB.X * MtxAdaptMa.m00 + RefWhiteRGB.Y * MtxAdaptMa.m10 + RefWhiteRGB.Z * MtxAdaptMa.m20;
	const Bd = RefWhiteRGB.X * MtxAdaptMa.m01 + RefWhiteRGB.Y * MtxAdaptMa.m11 + RefWhiteRGB.Z * MtxAdaptMa.m21;
	const Cd = RefWhiteRGB.X * MtxAdaptMa.m02 + RefWhiteRGB.Y * MtxAdaptMa.m12 + RefWhiteRGB.Z * MtxAdaptMa.m22;
	const X1 = (x * MtxAdaptMa.m00 + y * MtxAdaptMa.m10 + z * MtxAdaptMa.m20) * (Ad / As);
	const Y1 = (x * MtxAdaptMa.m01 + y * MtxAdaptMa.m11 + z * MtxAdaptMa.m21) * (Bd / Bs);
	const Z1 = (x * MtxAdaptMa.m02 + y * MtxAdaptMa.m12 + z * MtxAdaptMa.m22) * (Cd / Cs);
	const X2 = X1 * MtxAdaptMaI.m00 + Y1 * MtxAdaptMaI.m10 + Z1 * MtxAdaptMaI.m20;
	const Y2 = X1 * MtxAdaptMaI.m01 + Y1 * MtxAdaptMaI.m11 + Z1 * MtxAdaptMaI.m21;
	const Z2 = X1 * MtxAdaptMaI.m02 + Y1 * MtxAdaptMaI.m12 + Z1 * MtxAdaptMaI.m22;
	const r = compand(X2 * MtxXYZ2RGB.m00 + Y2 * MtxXYZ2RGB.m10 + Z2 * MtxXYZ2RGB.m20);
	const g = compand(X2 * MtxXYZ2RGB.m01 + Y2 * MtxXYZ2RGB.m11 + Z2 * MtxXYZ2RGB.m21);
	const b = compand(X2 * MtxXYZ2RGB.m02 + Y2 * MtxXYZ2RGB.m12 + Z2 * MtxXYZ2RGB.m22);
	return [
		r * 255,
		g * 255,
		b * 255
	];
};
//#endregion
//#region node_modules/chroma-js/src/io/lab/rgb2lab.js
var rgb2lab = (...args) => {
	const [r, g, b, ...rest] = unpack_default(args, "rgb");
	const [x, y, z] = rgb2xyz(r, g, b);
	const [L, a, b_] = xyz2lab(x, y, z);
	return [
		L,
		a,
		b_,
		...rest.length > 0 && rest[0] < 1 ? [rest[0]] : []
	];
};
function xyz2lab(x, y, z) {
	const { Xn, Yn, Zn, kE, kK } = labConstants;
	const xr = x / Xn;
	const yr = y / Yn;
	const zr = z / Zn;
	const fx = xr > kE ? Math.pow(xr, 1 / 3) : (kK * xr + 16) / 116;
	const fy = yr > kE ? Math.pow(yr, 1 / 3) : (kK * yr + 16) / 116;
	const fz = zr > kE ? Math.pow(zr, 1 / 3) : (kK * zr + 16) / 116;
	return [
		116 * fy - 16,
		500 * (fx - fy),
		200 * (fy - fz)
	];
}
function gammaAdjustSRGB(companded) {
	const sign = Math.sign(companded);
	companded = Math.abs(companded);
	return (companded <= .04045 ? companded / 12.92 : Math.pow((companded + .055) / 1.055, 2.4)) * sign;
}
var rgb2xyz = (r, g, b) => {
	r = gammaAdjustSRGB(r / 255);
	g = gammaAdjustSRGB(g / 255);
	b = gammaAdjustSRGB(b / 255);
	const { MtxRGB2XYZ, MtxAdaptMa, MtxAdaptMaI, Xn, Yn, Zn, As, Bs, Cs } = labConstants;
	let x = r * MtxRGB2XYZ.m00 + g * MtxRGB2XYZ.m10 + b * MtxRGB2XYZ.m20;
	let y = r * MtxRGB2XYZ.m01 + g * MtxRGB2XYZ.m11 + b * MtxRGB2XYZ.m21;
	let z = r * MtxRGB2XYZ.m02 + g * MtxRGB2XYZ.m12 + b * MtxRGB2XYZ.m22;
	const Ad = Xn * MtxAdaptMa.m00 + Yn * MtxAdaptMa.m10 + Zn * MtxAdaptMa.m20;
	const Bd = Xn * MtxAdaptMa.m01 + Yn * MtxAdaptMa.m11 + Zn * MtxAdaptMa.m21;
	const Cd = Xn * MtxAdaptMa.m02 + Yn * MtxAdaptMa.m12 + Zn * MtxAdaptMa.m22;
	let X = x * MtxAdaptMa.m00 + y * MtxAdaptMa.m10 + z * MtxAdaptMa.m20;
	let Y = x * MtxAdaptMa.m01 + y * MtxAdaptMa.m11 + z * MtxAdaptMa.m21;
	let Z = x * MtxAdaptMa.m02 + y * MtxAdaptMa.m12 + z * MtxAdaptMa.m22;
	X *= Ad / As;
	Y *= Bd / Bs;
	Z *= Cd / Cs;
	x = X * MtxAdaptMaI.m00 + Y * MtxAdaptMaI.m10 + Z * MtxAdaptMaI.m20;
	y = X * MtxAdaptMaI.m01 + Y * MtxAdaptMaI.m11 + Z * MtxAdaptMaI.m21;
	z = X * MtxAdaptMaI.m02 + Y * MtxAdaptMaI.m12 + Z * MtxAdaptMaI.m22;
	return [
		x,
		y,
		z
	];
};
//#endregion
//#region node_modules/chroma-js/src/io/lab/index.js
Color.prototype.lab = function() {
	return rgb2lab(this._rgb);
};
var lab$1 = (...args) => new Color(...args, "lab");
Object.assign(chroma, {
	lab: lab$1,
	getLabWhitePoint,
	setLabWhitePoint
});
input_default.format.lab = lab2rgb;
input_default.autodetect.push({
	p: 2,
	test: (...args) => {
		args = unpack_default(args, "lab");
		if (type_default(args) === "array" && args.length === 3) return "lab";
	}
});
//#endregion
//#region node_modules/chroma-js/src/ops/darken.js
Color.prototype.darken = function(amount = 1) {
	const me = this;
	const lab = me.lab();
	lab[0] -= labConstants.Kn * amount;
	return new Color(lab, "lab").alpha(me.alpha(), true);
};
Color.prototype.brighten = function(amount = 1) {
	return this.darken(-amount);
};
Color.prototype.darker = Color.prototype.darken;
Color.prototype.brighter = Color.prototype.brighten;
//#endregion
//#region node_modules/chroma-js/src/ops/get.js
Color.prototype.get = function(mc) {
	const [mode, channel] = mc.split(".");
	const src = this[mode]();
	if (channel) {
		const i = mode.indexOf(channel) - (mode.substr(0, 2) === "ok" ? 2 : 0);
		if (i > -1) return src[i];
		throw new Error(`unknown channel ${channel} in mode ${mode}`);
	} else return src;
};
//#endregion
//#region node_modules/chroma-js/src/ops/luminance.js
var { pow: pow$6 } = Math;
var EPS = 1e-7;
var MAX_ITER = 20;
Color.prototype.luminance = function(lum, mode = "rgb") {
	if (lum !== void 0 && type_default(lum) === "number") {
		if (lum === 0) return new Color([
			0,
			0,
			0,
			this._rgb[3]
		], "rgb");
		if (lum === 1) return new Color([
			255,
			255,
			255,
			this._rgb[3]
		], "rgb");
		let cur_lum = this.luminance();
		let max_iter = MAX_ITER;
		const test = (low, high) => {
			const mid = low.interpolate(high, .5, mode);
			const lm = mid.luminance();
			if (Math.abs(lum - lm) < EPS || !max_iter--) return mid;
			return lm > lum ? test(low, mid) : test(mid, high);
		};
		return new Color([...(cur_lum > lum ? test(new Color([
			0,
			0,
			0
		]), this) : test(this, new Color([
			255,
			255,
			255
		]))).rgb(), this._rgb[3]]);
	}
	return rgb2luminance(...this._rgb.slice(0, 3));
};
var rgb2luminance = (r, g, b) => {
	r = luminance_x(r);
	g = luminance_x(g);
	b = luminance_x(b);
	return .2126 * r + .7152 * g + .0722 * b;
};
var luminance_x = (x) => {
	x /= 255;
	return x <= .03928 ? x / 12.92 : pow$6((x + .055) / 1.055, 2.4);
};
//#endregion
//#region node_modules/chroma-js/src/interpolator/index.js
var interpolator_default = {};
//#endregion
//#region node_modules/chroma-js/src/generator/mix.js
var mix_default = (col1, col2, f = .5, ...rest) => {
	let mode = rest[0] || "lrgb";
	if (!interpolator_default[mode] && !rest.length) mode = Object.keys(interpolator_default)[0];
	if (!interpolator_default[mode]) throw new Error(`interpolation mode ${mode} is not defined`);
	if (type_default(col1) !== "object") col1 = new Color(col1);
	if (type_default(col2) !== "object") col2 = new Color(col2);
	return interpolator_default[mode](col1, col2, f).alpha(col1.alpha() + f * (col2.alpha() - col1.alpha()));
};
//#endregion
//#region node_modules/chroma-js/src/ops/mix.js
Color.prototype.mix = Color.prototype.interpolate = function(col2, f = .5, ...rest) {
	return mix_default(this, col2, f, ...rest);
};
//#endregion
//#region node_modules/chroma-js/src/ops/premultiply.js
Color.prototype.premultiply = function(mutate = false) {
	const rgb = this._rgb;
	const a = rgb[3];
	if (mutate) {
		this._rgb = [
			rgb[0] * a,
			rgb[1] * a,
			rgb[2] * a,
			a
		];
		return this;
	} else return new Color([
		rgb[0] * a,
		rgb[1] * a,
		rgb[2] * a,
		a
	], "rgb");
};
//#endregion
//#region node_modules/chroma-js/src/io/lch/lch2lab.js
var { sin: sin$3, cos: cos$4 } = Math;
var lch2lab = (...args) => {
	let [l, c, h] = unpack_default(args, "lch");
	if (isNaN(h)) h = 0;
	h = h * DEG2RAD;
	return [
		l,
		cos$4(h) * c,
		sin$3(h) * c
	];
};
//#endregion
//#region node_modules/chroma-js/src/io/lch/lch2rgb.js
var lch2rgb = (...args) => {
	args = unpack_default(args, "lch");
	const [l, c, h] = args;
	const [L, a, b_] = lch2lab(l, c, h);
	const [r, g, b] = lab2rgb(L, a, b_);
	return [
		r,
		g,
		b,
		args.length > 3 ? args[3] : 1
	];
};
//#endregion
//#region node_modules/chroma-js/src/io/lch/hcl2rgb.js
var hcl2rgb = (...args) => {
	return lch2rgb(...reverse3(unpack_default(args, "hcl")));
};
//#endregion
//#region node_modules/chroma-js/src/io/lch/lab2lch.js
var { sqrt: sqrt$4, atan2: atan2$2, round: round$4 } = Math;
var lab2lch = (...args) => {
	const [l, a, b] = unpack_default(args, "lab");
	const c = sqrt$4(a * a + b * b);
	let h = (atan2$2(b, a) * RAD2DEG + 360) % 360;
	if (round$4(c * 1e4) === 0) h = NaN;
	return [
		l,
		c,
		h
	];
};
//#endregion
//#region node_modules/chroma-js/src/io/lch/rgb2lch.js
var rgb2lch = (...args) => {
	const [r, g, b, ...rest] = unpack_default(args, "rgb");
	const [l, a, b_] = rgb2lab(r, g, b);
	const [L, c, h] = lab2lch(l, a, b_);
	return [
		L,
		c,
		h,
		...rest.length > 0 && rest[0] < 1 ? [rest[0]] : []
	];
};
//#endregion
//#region node_modules/chroma-js/src/io/lch/index.js
Color.prototype.lch = function() {
	return rgb2lch(this._rgb);
};
Color.prototype.hcl = function() {
	return reverse3(rgb2lch(this._rgb));
};
var lch$1 = (...args) => new Color(...args, "lch");
var hcl = (...args) => new Color(...args, "hcl");
Object.assign(chroma, {
	lch: lch$1,
	hcl
});
input_default.format.lch = lch2rgb;
input_default.format.hcl = hcl2rgb;
["lch", "hcl"].forEach((m) => input_default.autodetect.push({
	p: 2,
	test: (...args) => {
		args = unpack_default(args, m);
		if (type_default(args) === "array" && args.length === 3) return m;
	}
}));
//#endregion
//#region node_modules/chroma-js/src/ops/saturate.js
Color.prototype.saturate = function(amount = 1) {
	const me = this;
	const lch = me.lch();
	lch[1] += labConstants.Kn * amount;
	if (lch[1] < 0) lch[1] = 0;
	return new Color(lch, "lch").alpha(me.alpha(), true);
};
Color.prototype.desaturate = function(amount = 1) {
	return this.saturate(-amount);
};
//#endregion
//#region node_modules/chroma-js/src/ops/set.js
Color.prototype.set = function(mc, value, mutate = false) {
	const [mode, channel] = mc.split(".");
	const src = this[mode]();
	if (channel) {
		const i = mode.indexOf(channel) - (mode.substr(0, 2) === "ok" ? 2 : 0);
		if (i > -1) {
			if (type_default(value) == "string") switch (value.charAt(0)) {
				case "+":
					src[i] += +value;
					break;
				case "-":
					src[i] += +value;
					break;
				case "*":
					src[i] *= +value.substr(1);
					break;
				case "/":
					src[i] /= +value.substr(1);
					break;
				default: src[i] = +value;
			}
			else if (type_default(value) === "number") src[i] = value;
			else throw new Error(`unsupported value for Color.set`);
			const out = new Color(src, mode);
			if (mutate) {
				this._rgb = out._rgb;
				return this;
			}
			return out;
		}
		throw new Error(`unknown channel ${channel} in mode ${mode}`);
	} else return src;
};
//#endregion
//#region node_modules/chroma-js/src/ops/shade.js
Color.prototype.tint = function(f = .5, ...rest) {
	return mix_default(this, "white", f, ...rest);
};
Color.prototype.shade = function(f = .5, ...rest) {
	return mix_default(this, "black", f, ...rest);
};
//#endregion
//#region node_modules/chroma-js/src/interpolator/rgb.js
var rgb$1 = (col1, col2, f) => {
	const xyz0 = col1._rgb;
	const xyz1 = col2._rgb;
	return new Color(xyz0[0] + f * (xyz1[0] - xyz0[0]), xyz0[1] + f * (xyz1[1] - xyz0[1]), xyz0[2] + f * (xyz1[2] - xyz0[2]), "rgb");
};
interpolator_default.rgb = rgb$1;
//#endregion
//#region node_modules/chroma-js/src/interpolator/lrgb.js
var { sqrt: sqrt$3, pow: pow$5 } = Math;
var lrgb = (col1, col2, f) => {
	const [x1, y1, z1] = col1._rgb;
	const [x2, y2, z2] = col2._rgb;
	return new Color(sqrt$3(pow$5(x1, 2) * (1 - f) + pow$5(x2, 2) * f), sqrt$3(pow$5(y1, 2) * (1 - f) + pow$5(y2, 2) * f), sqrt$3(pow$5(z1, 2) * (1 - f) + pow$5(z2, 2) * f), "rgb");
};
interpolator_default.lrgb = lrgb;
//#endregion
//#region node_modules/chroma-js/src/interpolator/lab.js
var lab = (col1, col2, f) => {
	const xyz0 = col1.lab();
	const xyz1 = col2.lab();
	return new Color(xyz0[0] + f * (xyz1[0] - xyz0[0]), xyz0[1] + f * (xyz1[1] - xyz0[1]), xyz0[2] + f * (xyz1[2] - xyz0[2]), "lab");
};
interpolator_default.lab = lab;
//#endregion
//#region node_modules/chroma-js/src/interpolator/_hsx.js
var _hsx_default = (col1, col2, f, m) => {
	let xyz0, xyz1;
	if (m === "hsl") {
		xyz0 = col1.hsl();
		xyz1 = col2.hsl();
	} else if (m === "hsv") {
		xyz0 = col1.hsv();
		xyz1 = col2.hsv();
	} else if (m === "hcg") {
		xyz0 = col1.hcg();
		xyz1 = col2.hcg();
	} else if (m === "hsi") {
		xyz0 = col1.hsi();
		xyz1 = col2.hsi();
	} else if (m === "lch" || m === "hcl") {
		m = "hcl";
		xyz0 = col1.hcl();
		xyz1 = col2.hcl();
	} else if (m === "oklch") {
		xyz0 = col1.oklch().reverse();
		xyz1 = col2.oklch().reverse();
	}
	let hue0, hue1, sat0, sat1, lbv0, lbv1;
	if (m.substr(0, 1) === "h" || m === "oklch") {
		[hue0, sat0, lbv0] = xyz0;
		[hue1, sat1, lbv1] = xyz1;
	}
	let sat, hue, lbv, dh;
	if (!isNaN(hue0) && !isNaN(hue1)) {
		if (hue1 > hue0 && hue1 - hue0 > 180) dh = hue1 - (hue0 + 360);
		else if (hue1 < hue0 && hue0 - hue1 > 180) dh = hue1 + 360 - hue0;
		else dh = hue1 - hue0;
		hue = hue0 + f * dh;
	} else if (!isNaN(hue0)) {
		hue = hue0;
		if ((lbv1 == 1 || lbv1 == 0) && m != "hsv") sat = sat0;
	} else if (!isNaN(hue1)) {
		hue = hue1;
		if ((lbv0 == 1 || lbv0 == 0) && m != "hsv") sat = sat1;
	} else hue = NaN;
	if (sat === void 0) sat = sat0 + f * (sat1 - sat0);
	lbv = lbv0 + f * (lbv1 - lbv0);
	return m === "oklch" ? new Color([
		lbv,
		sat,
		hue
	], m) : new Color([
		hue,
		sat,
		lbv
	], m);
};
//#endregion
//#region node_modules/chroma-js/src/interpolator/lch.js
var lch = (col1, col2, f) => {
	return _hsx_default(col1, col2, f, "lch");
};
interpolator_default.lch = lch;
interpolator_default.hcl = lch;
//#endregion
//#region node_modules/chroma-js/src/io/num/num2rgb.js
var num2rgb = (num) => {
	if (type_default(num) == "number" && num >= 0 && num <= 16777215) return [
		num >> 16,
		num >> 8 & 255,
		num & 255,
		1
	];
	throw new Error("unknown num color: " + num);
};
//#endregion
//#region node_modules/chroma-js/src/io/num/rgb2num.js
var rgb2num = (...args) => {
	const [r, g, b] = unpack_default(args, "rgb");
	return (r << 16) + (g << 8) + b;
};
//#endregion
//#region node_modules/chroma-js/src/io/num/index.js
Color.prototype.num = function() {
	return rgb2num(this._rgb);
};
var num$1 = (...args) => new Color(...args, "num");
Object.assign(chroma, { num: num$1 });
input_default.format.num = num2rgb;
input_default.autodetect.push({
	p: 5,
	test: (...args) => {
		if (args.length === 1 && type_default(args[0]) === "number" && args[0] >= 0 && args[0] <= 16777215) return "num";
	}
});
//#endregion
//#region node_modules/chroma-js/src/interpolator/num.js
var num = (col1, col2, f) => {
	const c1 = col1.num();
	return new Color(c1 + f * (col2.num() - c1), "num");
};
interpolator_default.num = num;
//#endregion
//#region node_modules/chroma-js/src/io/hcg/hcg2rgb.js
var { floor: floor$3 } = Math;
var hcg2rgb = (...args) => {
	args = unpack_default(args, "hcg");
	let [h, c, _g] = args;
	let r, g, b;
	_g = _g * 255;
	const _c = c * 255;
	if (c === 0) r = g = b = _g;
	else {
		if (h === 360) h = 0;
		if (h > 360) h -= 360;
		if (h < 0) h += 360;
		h /= 60;
		const i = floor$3(h);
		const f = h - i;
		const p = _g * (1 - c);
		const q = p + _c * (1 - f);
		const t = p + _c * f;
		const v = p + _c;
		switch (i) {
			case 0:
				[r, g, b] = [
					v,
					t,
					p
				];
				break;
			case 1:
				[r, g, b] = [
					q,
					v,
					p
				];
				break;
			case 2:
				[r, g, b] = [
					p,
					v,
					t
				];
				break;
			case 3:
				[r, g, b] = [
					p,
					q,
					v
				];
				break;
			case 4:
				[r, g, b] = [
					t,
					p,
					v
				];
				break;
			case 5:
				[r, g, b] = [
					v,
					p,
					q
				];
				break;
		}
	}
	return [
		r,
		g,
		b,
		args.length > 3 ? args[3] : 1
	];
};
//#endregion
//#region node_modules/chroma-js/src/io/hcg/rgb2hcg.js
var rgb2hcg = (...args) => {
	const [r, g, b] = unpack_default(args, "rgb");
	const minRgb = min$3(r, g, b);
	const maxRgb = max$3(r, g, b);
	const delta = maxRgb - minRgb;
	const c = delta * 100 / 255;
	const _g = minRgb / (255 - delta) * 100;
	let h;
	if (delta === 0) h = NaN;
	else {
		if (r === maxRgb) h = (g - b) / delta;
		if (g === maxRgb) h = 2 + (b - r) / delta;
		if (b === maxRgb) h = 4 + (r - g) / delta;
		h *= 60;
		if (h < 0) h += 360;
	}
	return [
		h,
		c,
		_g
	];
};
//#endregion
//#region node_modules/chroma-js/src/io/hcg/index.js
Color.prototype.hcg = function() {
	return rgb2hcg(this._rgb);
};
var hcg$1 = (...args) => new Color(...args, "hcg");
chroma.hcg = hcg$1;
input_default.format.hcg = hcg2rgb;
input_default.autodetect.push({
	p: 1,
	test: (...args) => {
		args = unpack_default(args, "hcg");
		if (type_default(args) === "array" && args.length === 3) return "hcg";
	}
});
//#endregion
//#region node_modules/chroma-js/src/interpolator/hcg.js
var hcg = (col1, col2, f) => {
	return _hsx_default(col1, col2, f, "hcg");
};
interpolator_default.hcg = hcg;
//#endregion
//#region node_modules/chroma-js/src/io/hsi/hsi2rgb.js
var { cos: cos$3 } = Math;
var hsi2rgb = (...args) => {
	args = unpack_default(args, "hsi");
	let [h, s, i] = args;
	let r, g, b;
	if (isNaN(h)) h = 0;
	if (isNaN(s)) s = 0;
	if (h > 360) h -= 360;
	if (h < 0) h += 360;
	h /= 360;
	if (h < 1 / 3) {
		b = (1 - s) / 3;
		r = (1 + s * cos$3(TWOPI * h) / cos$3(PITHIRD - TWOPI * h)) / 3;
		g = 1 - (b + r);
	} else if (h < 2 / 3) {
		h -= 1 / 3;
		r = (1 - s) / 3;
		g = (1 + s * cos$3(TWOPI * h) / cos$3(PITHIRD - TWOPI * h)) / 3;
		b = 1 - (r + g);
	} else {
		h -= 2 / 3;
		g = (1 - s) / 3;
		b = (1 + s * cos$3(TWOPI * h) / cos$3(PITHIRD - TWOPI * h)) / 3;
		r = 1 - (g + b);
	}
	r = limit_default(i * r * 3);
	g = limit_default(i * g * 3);
	b = limit_default(i * b * 3);
	return [
		r * 255,
		g * 255,
		b * 255,
		args.length > 3 ? args[3] : 1
	];
};
//#endregion
//#region node_modules/chroma-js/src/io/hsi/rgb2hsi.js
var { min: min$2, sqrt: sqrt$2, acos } = Math;
var rgb2hsi = (...args) => {
	let [r, g, b] = unpack_default(args, "rgb");
	r /= 255;
	g /= 255;
	b /= 255;
	let h;
	const min_ = min$2(r, g, b);
	const i = (r + g + b) / 3;
	const s = i > 0 ? 1 - min_ / i : 0;
	if (s === 0) h = NaN;
	else {
		h = (r - g + (r - b)) / 2;
		h /= sqrt$2((r - g) * (r - g) + (r - b) * (g - b));
		h = acos(h);
		if (b > g) h = TWOPI - h;
		h /= TWOPI;
	}
	return [
		h * 360,
		s,
		i
	];
};
//#endregion
//#region node_modules/chroma-js/src/io/hsi/index.js
Color.prototype.hsi = function() {
	return rgb2hsi(this._rgb);
};
var hsi$1 = (...args) => new Color(...args, "hsi");
chroma.hsi = hsi$1;
input_default.format.hsi = hsi2rgb;
input_default.autodetect.push({
	p: 2,
	test: (...args) => {
		args = unpack_default(args, "hsi");
		if (type_default(args) === "array" && args.length === 3) return "hsi";
	}
});
//#endregion
//#region node_modules/chroma-js/src/interpolator/hsi.js
var hsi = (col1, col2, f) => {
	return _hsx_default(col1, col2, f, "hsi");
};
interpolator_default.hsi = hsi;
//#endregion
//#region node_modules/chroma-js/src/io/hsl/hsl2rgb.js
var hsl2rgb = (...args) => {
	args = unpack_default(args, "hsl");
	const [h, s, l] = args;
	let r, g, b;
	if (s === 0) r = g = b = l * 255;
	else {
		const t3 = [
			0,
			0,
			0
		];
		const c = [
			0,
			0,
			0
		];
		const t2 = l < .5 ? l * (1 + s) : l + s - l * s;
		const t1 = 2 * l - t2;
		const h_ = h / 360;
		t3[0] = h_ + 1 / 3;
		t3[1] = h_;
		t3[2] = h_ - 1 / 3;
		for (let i = 0; i < 3; i++) {
			if (t3[i] < 0) t3[i] += 1;
			if (t3[i] > 1) t3[i] -= 1;
			if (6 * t3[i] < 1) c[i] = t1 + (t2 - t1) * 6 * t3[i];
			else if (2 * t3[i] < 1) c[i] = t2;
			else if (3 * t3[i] < 2) c[i] = t1 + (t2 - t1) * (2 / 3 - t3[i]) * 6;
			else c[i] = t1;
		}
		[r, g, b] = [
			c[0] * 255,
			c[1] * 255,
			c[2] * 255
		];
	}
	if (args.length > 3) return [
		r,
		g,
		b,
		args[3]
	];
	return [
		r,
		g,
		b,
		1
	];
};
//#endregion
//#region node_modules/chroma-js/src/io/hsl/rgb2hsl.js
var rgb2hsl$1 = (...args) => {
	args = unpack_default(args, "rgba");
	let [r, g, b] = args;
	r /= 255;
	g /= 255;
	b /= 255;
	const minRgb = min$3(r, g, b);
	const maxRgb = max$3(r, g, b);
	const l = (maxRgb + minRgb) / 2;
	let s, h;
	if (maxRgb === minRgb) {
		s = 0;
		h = NaN;
	} else s = l < .5 ? (maxRgb - minRgb) / (maxRgb + minRgb) : (maxRgb - minRgb) / (2 - maxRgb - minRgb);
	if (r == maxRgb) h = (g - b) / (maxRgb - minRgb);
	else if (g == maxRgb) h = 2 + (b - r) / (maxRgb - minRgb);
	else if (b == maxRgb) h = 4 + (r - g) / (maxRgb - minRgb);
	h *= 60;
	if (h < 0) h += 360;
	if (args.length > 3 && args[3] !== void 0) return [
		h,
		s,
		l,
		args[3]
	];
	return [
		h,
		s,
		l
	];
};
//#endregion
//#region node_modules/chroma-js/src/io/hsl/index.js
Color.prototype.hsl = function() {
	return rgb2hsl$1(this._rgb);
};
var hsl$1 = (...args) => new Color(...args, "hsl");
chroma.hsl = hsl$1;
input_default.format.hsl = hsl2rgb;
input_default.autodetect.push({
	p: 2,
	test: (...args) => {
		args = unpack_default(args, "hsl");
		if (type_default(args) === "array" && args.length === 3) return "hsl";
	}
});
//#endregion
//#region node_modules/chroma-js/src/interpolator/hsl.js
var hsl = (col1, col2, f) => {
	return _hsx_default(col1, col2, f, "hsl");
};
interpolator_default.hsl = hsl;
//#endregion
//#region node_modules/chroma-js/src/io/hsv/hsv2rgb.js
var { floor: floor$2 } = Math;
var hsv2rgb = (...args) => {
	args = unpack_default(args, "hsv");
	let [h, s, v] = args;
	let r, g, b;
	v *= 255;
	if (s === 0) r = g = b = v;
	else {
		if (h === 360) h = 0;
		if (h > 360) h -= 360;
		if (h < 0) h += 360;
		h /= 60;
		const i = floor$2(h);
		const f = h - i;
		const p = v * (1 - s);
		const q = v * (1 - s * f);
		const t = v * (1 - s * (1 - f));
		switch (i) {
			case 0:
				[r, g, b] = [
					v,
					t,
					p
				];
				break;
			case 1:
				[r, g, b] = [
					q,
					v,
					p
				];
				break;
			case 2:
				[r, g, b] = [
					p,
					v,
					t
				];
				break;
			case 3:
				[r, g, b] = [
					p,
					q,
					v
				];
				break;
			case 4:
				[r, g, b] = [
					t,
					p,
					v
				];
				break;
			case 5:
				[r, g, b] = [
					v,
					p,
					q
				];
				break;
		}
	}
	return [
		r,
		g,
		b,
		args.length > 3 ? args[3] : 1
	];
};
//#endregion
//#region node_modules/chroma-js/src/io/hsv/rgb2hsv.js
var { min: min$1, max: max$2 } = Math;
var rgb2hsl = (...args) => {
	args = unpack_default(args, "rgb");
	let [r, g, b] = args;
	const min_ = min$1(r, g, b);
	const max_ = max$2(r, g, b);
	const delta = max_ - min_;
	let h, s, v;
	v = max_ / 255;
	if (max_ === 0) {
		h = NaN;
		s = 0;
	} else {
		s = delta / max_;
		if (r === max_) h = (g - b) / delta;
		if (g === max_) h = 2 + (b - r) / delta;
		if (b === max_) h = 4 + (r - g) / delta;
		h *= 60;
		if (h < 0) h += 360;
	}
	return [
		h,
		s,
		v
	];
};
//#endregion
//#region node_modules/chroma-js/src/io/hsv/index.js
Color.prototype.hsv = function() {
	return rgb2hsl(this._rgb);
};
var hsv$1 = (...args) => new Color(...args, "hsv");
chroma.hsv = hsv$1;
input_default.format.hsv = hsv2rgb;
input_default.autodetect.push({
	p: 2,
	test: (...args) => {
		args = unpack_default(args, "hsv");
		if (type_default(args) === "array" && args.length === 3) return "hsv";
	}
});
//#endregion
//#region node_modules/chroma-js/src/interpolator/hsv.js
var hsv = (col1, col2, f) => {
	return _hsx_default(col1, col2, f, "hsv");
};
interpolator_default.hsv = hsv;
//#endregion
//#region node_modules/chroma-js/src/utils/multiply-matrices.js
function multiplyMatrices(A, B) {
	let m = A.length;
	if (!Array.isArray(A[0])) A = [A];
	if (!Array.isArray(B[0])) B = B.map((x) => [x]);
	let p = B[0].length;
	let B_cols = B[0].map((_, i) => B.map((x) => x[i]));
	let product = A.map((row) => B_cols.map((col) => {
		if (!Array.isArray(row)) return col.reduce((a, c) => a + c * row, 0);
		return row.reduce((a, c, i) => a + c * (col[i] || 0), 0);
	}));
	if (m === 1) product = product[0];
	if (p === 1) return product.map((x) => x[0]);
	return product;
}
//#endregion
//#region node_modules/chroma-js/src/io/oklab/oklab2rgb.js
var oklab2rgb = (...args) => {
	args = unpack_default(args, "lab");
	const [L, a, b, ...rest] = args;
	const [X, Y, Z] = OKLab_to_XYZ([
		L,
		a,
		b
	]);
	const [r, g, b_] = xyz2rgb(X, Y, Z);
	return [
		r,
		g,
		b_,
		...rest.length > 0 && rest[0] < 1 ? [rest[0]] : []
	];
};
function OKLab_to_XYZ(OKLab) {
	return multiplyMatrices([
		[
			1.2268798758459243,
			-.5578149944602171,
			.2813910456659647
		],
		[
			-.0405757452148008,
			1.112286803280317,
			-.0717110580655164
		],
		[
			-.0763729366746601,
			-.4214933324022432,
			1.5869240198367816
		]
	], multiplyMatrices([
		[
			1,
			.3963377773761749,
			.2158037573099136
		],
		[
			1,
			-.1055613458156586,
			-.0638541728258133
		],
		[
			1,
			-.0894841775298119,
			-1.2914855480194092
		]
	], OKLab).map((c) => c ** 3));
}
//#endregion
//#region node_modules/chroma-js/src/io/oklab/rgb2oklab.js
var rgb2oklab = (...args) => {
	const [r, g, b, ...rest] = unpack_default(args, "rgb");
	return [...XYZ_to_OKLab(rgb2xyz(r, g, b)), ...rest.length > 0 && rest[0] < 1 ? [rest[0]] : []];
};
function XYZ_to_OKLab(XYZ) {
	return multiplyMatrices([
		[
			.210454268309314,
			.7936177747023054,
			-.0040720430116193
		],
		[
			1.9779985324311684,
			-2.42859224204858,
			.450593709617411
		],
		[
			.0259040424655478,
			.7827717124575296,
			-.8086757549230774
		]
	], multiplyMatrices([
		[
			.819022437996703,
			.3619062600528904,
			-.1288737815209879
		],
		[
			.0329836539323885,
			.9292868615863434,
			.0361446663506424
		],
		[
			.0481771893596242,
			.2642395317527308,
			.6335478284694309
		]
	], XYZ).map((c) => Math.cbrt(c)));
}
//#endregion
//#region node_modules/chroma-js/src/io/oklab/index.js
Color.prototype.oklab = function() {
	return rgb2oklab(this._rgb);
};
var oklab$1 = (...args) => new Color(...args, "oklab");
Object.assign(chroma, { oklab: oklab$1 });
input_default.format.oklab = oklab2rgb;
input_default.autodetect.push({
	p: 2,
	test: (...args) => {
		args = unpack_default(args, "oklab");
		if (type_default(args) === "array" && args.length === 3) return "oklab";
	}
});
//#endregion
//#region node_modules/chroma-js/src/interpolator/oklab.js
var oklab = (col1, col2, f) => {
	const xyz0 = col1.oklab();
	const xyz1 = col2.oklab();
	return new Color(xyz0[0] + f * (xyz1[0] - xyz0[0]), xyz0[1] + f * (xyz1[1] - xyz0[1]), xyz0[2] + f * (xyz1[2] - xyz0[2]), "oklab");
};
interpolator_default.oklab = oklab;
//#endregion
//#region node_modules/chroma-js/src/interpolator/oklch.js
var oklch$1 = (col1, col2, f) => {
	return _hsx_default(col1, col2, f, "oklch");
};
interpolator_default.oklch = oklch$1;
//#endregion
//#region node_modules/chroma-js/src/generator/average.js
var { pow: pow$4, sqrt: sqrt$1, PI: PI$1, cos: cos$2, sin: sin$2, atan2: atan2$1 } = Math;
var average_default = (colors, mode = "lrgb", weights = null) => {
	const l = colors.length;
	if (!weights) weights = Array.from(new Array(l)).map(() => 1);
	const k = l / weights.reduce(function(a, b) {
		return a + b;
	});
	weights.forEach((w, i) => {
		weights[i] *= k;
	});
	colors = colors.map((c) => new Color(c));
	if (mode === "lrgb") return _average_lrgb(colors, weights);
	const first = colors.shift();
	const xyz = first.get(mode);
	const cnt = [];
	let dx = 0;
	let dy = 0;
	for (let i = 0; i < xyz.length; i++) {
		xyz[i] = (xyz[i] || 0) * weights[0];
		cnt.push(isNaN(xyz[i]) ? 0 : weights[0]);
		if (mode.charAt(i) === "h" && !isNaN(xyz[i])) {
			const A = xyz[i] / 180 * PI$1;
			dx += cos$2(A) * weights[0];
			dy += sin$2(A) * weights[0];
		}
	}
	let alpha = first.alpha() * weights[0];
	colors.forEach((c, ci) => {
		const xyz2 = c.get(mode);
		alpha += c.alpha() * weights[ci + 1];
		for (let i = 0; i < xyz.length; i++) if (!isNaN(xyz2[i])) {
			cnt[i] += weights[ci + 1];
			if (mode.charAt(i) === "h") {
				const A = xyz2[i] / 180 * PI$1;
				dx += cos$2(A) * weights[ci + 1];
				dy += sin$2(A) * weights[ci + 1];
			} else xyz[i] += xyz2[i] * weights[ci + 1];
		}
	});
	for (let i = 0; i < xyz.length; i++) if (mode.charAt(i) === "h") {
		let A = atan2$1(dy / cnt[i], dx / cnt[i]) / PI$1 * 180;
		while (A < 0) A += 360;
		while (A >= 360) A -= 360;
		xyz[i] = A;
	} else xyz[i] = xyz[i] / cnt[i];
	alpha /= l;
	return new Color(xyz, mode).alpha(alpha > .99999 ? 1 : alpha, true);
};
var _average_lrgb = (colors, weights) => {
	const l = colors.length;
	const xyz = [
		0,
		0,
		0,
		0
	];
	for (let i = 0; i < colors.length; i++) {
		const col = colors[i];
		const f = weights[i] / l;
		const rgb = col._rgb;
		xyz[0] += pow$4(rgb[0], 2) * f;
		xyz[1] += pow$4(rgb[1], 2) * f;
		xyz[2] += pow$4(rgb[2], 2) * f;
		xyz[3] += rgb[3] * f;
	}
	xyz[0] = sqrt$1(xyz[0]);
	xyz[1] = sqrt$1(xyz[1]);
	xyz[2] = sqrt$1(xyz[2]);
	if (xyz[3] > .9999999) xyz[3] = 1;
	return new Color(clip_rgb_default(xyz));
};
//#endregion
//#region node_modules/chroma-js/src/generator/scale.js
var { pow: pow$3 } = Math;
function scale_default(colors) {
	let _mode = "rgb";
	let _nacol = chroma("#ccc");
	let _spread = 0;
	let _positions = [0, 1];
	let _domain = [0, 1];
	let _pos = [];
	let _padding = [0, 0];
	let _classes = false;
	let _colors = [];
	let _out = false;
	let _min = 0;
	let _max = 1;
	let _correctLightness = false;
	let _colorCache = {};
	let _useCache = true;
	let _gamma = 1;
	const setColors = function(colors) {
		colors = colors || ["#fff", "#000"];
		if (colors && type_default(colors) === "string" && chroma.brewer && chroma.brewer[colors.toLowerCase()]) colors = chroma.brewer[colors.toLowerCase()];
		if (type_default(colors) === "array") {
			if (colors.length === 1) colors = [colors[0], colors[0]];
			colors = colors.slice(0);
			for (let c = 0; c < colors.length; c++) colors[c] = chroma(colors[c]);
			_pos.length = 0;
			for (let c = 0; c < colors.length; c++) _pos.push(c / (colors.length - 1));
		}
		resetCache();
		return _colors = colors;
	};
	const getClass = function(value) {
		if (_classes != null) {
			const n = _classes.length - 1;
			let i = 0;
			while (i < n && value >= _classes[i]) i++;
			return i - 1;
		}
		return 0;
	};
	let tMapLightness = (t) => t;
	let tMapDomain = (t) => t;
	const getColor = function(val, bypassMap) {
		let col, t;
		if (bypassMap == null) bypassMap = false;
		if (isNaN(val) || val === null) return _nacol;
		if (!bypassMap) if (_classes && _classes.length > 2) t = getClass(val) / (_classes.length - 2);
		else if (_max !== _min) t = (val - _min) / (_max - _min);
		else t = 1;
		else t = val;
		t = tMapDomain(t);
		if (!bypassMap) t = tMapLightness(t);
		if (_gamma !== 1) t = pow$3(t, _gamma);
		t = _padding[0] + t * (1 - _padding[0] - _padding[1]);
		t = limit_default(t, 0, 1);
		const k = Math.floor(t * 1e4);
		if (_useCache && _colorCache[k]) col = _colorCache[k];
		else {
			if (type_default(_colors) === "array") for (let i = 0; i < _pos.length; i++) {
				const p = _pos[i];
				if (t <= p) {
					col = _colors[i];
					break;
				}
				if (t >= p && i === _pos.length - 1) {
					col = _colors[i];
					break;
				}
				if (t > p && t < _pos[i + 1]) {
					t = (t - p) / (_pos[i + 1] - p);
					col = chroma.interpolate(_colors[i], _colors[i + 1], t, _mode);
					break;
				}
			}
			else if (type_default(_colors) === "function") col = _colors(t);
			if (_useCache) _colorCache[k] = col;
		}
		return col;
	};
	var resetCache = () => _colorCache = {};
	setColors(colors);
	const f = function(v) {
		const c = chroma(getColor(v));
		if (_out && c[_out]) return c[_out]();
		else return c;
	};
	f.classes = function(classes) {
		if (classes != null) {
			if (type_default(classes) === "array") {
				_classes = classes;
				_positions = [classes[0], classes[classes.length - 1]];
			} else {
				const d = chroma.analyze(_positions);
				if (classes === 0) _classes = [d.min, d.max];
				else _classes = chroma.limits(d, "e", classes);
			}
			return f;
		}
		return _classes;
	};
	f.domain = function(domain) {
		if (!arguments.length) return _domain;
		_domain = domain.slice(0);
		_min = domain[0];
		_max = domain[domain.length - 1];
		_pos = [];
		const k = _colors.length;
		if (domain.length === k && _min !== _max) for (let d of Array.from(domain)) _pos.push((d - _min) / (_max - _min));
		else {
			for (let c = 0; c < k; c++) _pos.push(c / (k - 1));
			if (domain.length > 2) {
				const tOut = domain.map((d, i) => i / (domain.length - 1));
				const tBreaks = domain.map((d) => (d - _min) / (_max - _min));
				if (!tBreaks.every((val, i) => tOut[i] === val)) tMapDomain = (t) => {
					if (t <= 0 || t >= 1) return t;
					let i = 0;
					while (t >= tBreaks[i + 1]) i++;
					const f = (t - tBreaks[i]) / (tBreaks[i + 1] - tBreaks[i]);
					return tOut[i] + f * (tOut[i + 1] - tOut[i]);
				};
			}
		}
		_positions = [_min, _max];
		return f;
	};
	f.mode = function(_m) {
		if (!arguments.length) return _mode;
		_mode = _m;
		resetCache();
		return f;
	};
	f.range = function(colors, _pos) {
		setColors(colors, _pos);
		return f;
	};
	f.out = function(_o) {
		_out = _o;
		return f;
	};
	f.spread = function(val) {
		if (!arguments.length) return _spread;
		_spread = val;
		return f;
	};
	f.correctLightness = function(v) {
		if (v == null) v = true;
		_correctLightness = v;
		resetCache();
		if (_correctLightness) tMapLightness = function(t) {
			const L0 = getColor(0, true).lab()[0];
			const L1 = getColor(1, true).lab()[0];
			const pol = L0 > L1;
			let L_actual = getColor(t, true).lab()[0];
			const L_ideal = L0 + (L1 - L0) * t;
			let L_diff = L_actual - L_ideal;
			let t0 = 0;
			let t1 = 1;
			let max_iter = 20;
			while (Math.abs(L_diff) > .01 && max_iter-- > 0) (function() {
				if (pol) L_diff *= -1;
				if (L_diff < 0) {
					t0 = t;
					t += (t1 - t) * .5;
				} else {
					t1 = t;
					t += (t0 - t) * .5;
				}
				L_actual = getColor(t, true).lab()[0];
				return L_diff = L_actual - L_ideal;
			})();
			return t;
		};
		else tMapLightness = (t) => t;
		return f;
	};
	f.padding = function(p) {
		if (p != null) {
			if (type_default(p) === "number") p = [p, p];
			_padding = p;
			return f;
		} else return _padding;
	};
	f.colors = function(numColors, out) {
		if (arguments.length < 2) out = "hex";
		let result = [];
		if (arguments.length === 0) result = _colors.slice(0);
		else if (numColors === 1) result = [f(.5)];
		else if (numColors > 1) {
			const dm = _positions[0];
			const dd = _positions[1] - dm;
			result = __range__(0, numColors, false).map((i) => f(dm + i / (numColors - 1) * dd));
		} else {
			colors = [];
			let samples = [];
			if (_classes && _classes.length > 2) for (let i = 1, end = _classes.length, asc = 1 <= end; asc ? i < end : i > end; asc ? i++ : i--) samples.push((_classes[i - 1] + _classes[i]) * .5);
			else samples = _positions;
			result = samples.map((v) => f(v));
		}
		if (chroma[out]) result = result.map((c) => c[out]());
		return result;
	};
	f.cache = function(c) {
		if (c != null) {
			_useCache = c;
			return f;
		} else return _useCache;
	};
	f.gamma = function(g) {
		if (g != null) {
			_gamma = g;
			return f;
		} else return _gamma;
	};
	f.nodata = function(d) {
		if (d != null) {
			_nacol = chroma(d);
			return f;
		} else return _nacol;
	};
	return f;
}
function __range__(left, right, inclusive) {
	let range = [];
	let ascending = left < right;
	let end = !inclusive ? right : ascending ? right + 1 : right - 1;
	for (let i = left; ascending ? i < end : i > end; ascending ? i++ : i--) range.push(i);
	return range;
}
//#endregion
//#region node_modules/chroma-js/src/generator/bezier.js
var binom_row = function(n) {
	let row = [1, 1];
	for (let i = 1; i < n; i++) {
		let newrow = [1];
		for (let j = 1; j <= row.length; j++) newrow[j] = (row[j] || 0) + row[j - 1];
		row = newrow;
	}
	return row;
};
var bezier = function(colors) {
	let I, lab0, lab1, lab2;
	colors = colors.map((c) => new Color(c));
	if (colors.length === 2) {
		[lab0, lab1] = colors.map((c) => c.lab());
		I = function(t) {
			return new Color([
				0,
				1,
				2
			].map((i) => lab0[i] + t * (lab1[i] - lab0[i])), "lab");
		};
	} else if (colors.length === 3) {
		[lab0, lab1, lab2] = colors.map((c) => c.lab());
		I = function(t) {
			return new Color([
				0,
				1,
				2
			].map((i) => (1 - t) * (1 - t) * lab0[i] + 2 * (1 - t) * t * lab1[i] + t * t * lab2[i]), "lab");
		};
	} else if (colors.length === 4) {
		let lab3;
		[lab0, lab1, lab2, lab3] = colors.map((c) => c.lab());
		I = function(t) {
			return new Color([
				0,
				1,
				2
			].map((i) => (1 - t) * (1 - t) * (1 - t) * lab0[i] + 3 * (1 - t) * (1 - t) * t * lab1[i] + 3 * (1 - t) * t * t * lab2[i] + t * t * t * lab3[i]), "lab");
		};
	} else if (colors.length >= 5) {
		let labs, row, n;
		labs = colors.map((c) => c.lab());
		n = colors.length - 1;
		row = binom_row(n);
		I = function(t) {
			const u = 1 - t;
			return new Color([
				0,
				1,
				2
			].map((i) => labs.reduce((sum, el, j) => sum + row[j] * u ** (n - j) * t ** j * el[i], 0)), "lab");
		};
	} else throw new RangeError("No point in running bezier with only one color.");
	return I;
};
var bezier_default = (colors) => {
	const f = bezier(colors);
	f.scale = () => scale_default(f);
	return f;
};
//#endregion
//#region node_modules/chroma-js/src/io/rgb/index.js
var { round: round$3 } = Math;
Color.prototype.rgb = function(rnd = true) {
	if (rnd === false) return this._rgb.slice(0, 3);
	return this._rgb.slice(0, 3).map(round$3);
};
Color.prototype.rgba = function(rnd = true) {
	return this._rgb.slice(0, 4).map((v, i) => {
		return i < 3 ? rnd === false ? v : round$3(v) : v;
	});
};
var rgb = (...args) => new Color(...args, "rgb");
Object.assign(chroma, { rgb });
input_default.format.rgb = (...args) => {
	const rgba = unpack_default(args, "rgba");
	if (rgba[3] === void 0) rgba[3] = 1;
	return rgba;
};
input_default.autodetect.push({
	p: 3,
	test: (...args) => {
		args = unpack_default(args, "rgba");
		if (type_default(args) === "array" && (args.length === 3 || args.length === 4 && type_default(args[3]) == "number" && args[3] >= 0 && args[3] <= 1)) return "rgb";
	}
});
//#endregion
//#region node_modules/chroma-js/src/generator/blend.js
var blend = (bottom, top, mode) => {
	if (!blend[mode]) throw new Error("unknown blend mode " + mode);
	return blend[mode](bottom, top);
};
var blend_f = (f) => (bottom, top) => {
	const c0 = chroma(top).rgb();
	const c1 = chroma(bottom).rgb();
	return chroma.rgb(f(c0, c1));
};
var each = (f) => (c0, c1) => {
	const out = [];
	out[0] = f(c0[0], c1[0]);
	out[1] = f(c0[1], c1[1]);
	out[2] = f(c0[2], c1[2]);
	return out;
};
var normal = (a) => a;
var multiply = (a, b) => a * b / 255;
var darken = (a, b) => a > b ? b : a;
var lighten = (a, b) => a > b ? a : b;
var screen = (a, b) => 255 * (1 - (1 - a / 255) * (1 - b / 255));
var overlay = (a, b) => b < 128 ? 2 * a * b / 255 : 255 * (1 - 2 * (1 - a / 255) * (1 - b / 255));
var burn = (a, b) => 255 * (1 - (1 - b / 255) / (a / 255));
var dodge = (a, b) => {
	if (a === 255) return 255;
	a = 255 * (b / 255) / (1 - a / 255);
	return a > 255 ? 255 : a;
};
blend.normal = blend_f(each(normal));
blend.multiply = blend_f(each(multiply));
blend.screen = blend_f(each(screen));
blend.overlay = blend_f(each(overlay));
blend.darken = blend_f(each(darken));
blend.lighten = blend_f(each(lighten));
blend.dodge = blend_f(each(dodge));
blend.burn = blend_f(each(burn));
//#endregion
//#region node_modules/chroma-js/src/generator/cubehelix.js
var { pow: pow$2, sin: sin$1, cos: cos$1 } = Math;
function cubehelix_default(start = 300, rotations = -1.5, hue = 1, gamma = 1, lightness = [0, 1]) {
	let dh = 0, dl;
	if (type_default(lightness) === "array") dl = lightness[1] - lightness[0];
	else {
		dl = 0;
		lightness = [lightness, lightness];
	}
	const f = function(fract) {
		const a = TWOPI * ((start + 120) / 360 + rotations * fract);
		const l = pow$2(lightness[0] + dl * fract, gamma);
		const amp = (dh !== 0 ? hue[0] + fract * dh : hue) * l * (1 - l) / 2;
		const cos_a = cos$1(a);
		const sin_a = sin$1(a);
		const r = l + amp * (-.14861 * cos_a + 1.78277 * sin_a);
		const g = l + amp * (-.29227 * cos_a - .90649 * sin_a);
		const b = l + amp * (1.97294 * cos_a);
		return chroma(clip_rgb_default([
			r * 255,
			g * 255,
			b * 255,
			1
		]));
	};
	f.start = function(s) {
		if (s == null) return start;
		start = s;
		return f;
	};
	f.rotations = function(r) {
		if (r == null) return rotations;
		rotations = r;
		return f;
	};
	f.gamma = function(g) {
		if (g == null) return gamma;
		gamma = g;
		return f;
	};
	f.hue = function(h) {
		if (h == null) return hue;
		hue = h;
		if (type_default(hue) === "array") {
			dh = hue[1] - hue[0];
			if (dh === 0) hue = hue[1];
		} else dh = 0;
		return f;
	};
	f.lightness = function(h) {
		if (h == null) return lightness;
		if (type_default(h) === "array") {
			lightness = h;
			dl = h[1] - h[0];
		} else {
			lightness = [h, h];
			dl = 0;
		}
		return f;
	};
	f.scale = () => chroma.scale(f);
	f.hue(hue);
	return f;
}
//#endregion
//#region node_modules/chroma-js/src/generator/random.js
var digits = "0123456789abcdef";
var { floor: floor$1, random } = Math;
/**
* Generates a random color.
* @param {() => number} rng - A random number generator function.
*/
var random_default = (rng = random) => {
	let code = "#";
	for (let i = 0; i < 6; i++) code += digits.charAt(floor$1(rng() * 16));
	return new Color(code, "hex");
};
//#endregion
//#region node_modules/chroma-js/src/utils/analyze.js
var { log: log$1, pow: pow$1, floor, abs: abs$1 } = Math;
function analyze(data, key = null) {
	const r = {
		min: Number.MAX_VALUE,
		max: Number.MAX_VALUE * -1,
		sum: 0,
		values: [],
		count: 0
	};
	if (type_default(data) === "object") data = Object.values(data);
	data.forEach((val) => {
		if (key && type_default(val) === "object") val = val[key];
		if (val !== void 0 && val !== null && !isNaN(val)) {
			r.values.push(val);
			r.sum += val;
			if (val < r.min) r.min = val;
			if (val > r.max) r.max = val;
			r.count += 1;
		}
	});
	r.domain = [r.min, r.max];
	r.limits = (mode, num) => limits(r, mode, num);
	return r;
}
function limits(data, mode = "equal", num = 7) {
	if (type_default(data) == "array") data = analyze(data);
	const { min, max } = data;
	const values = data.values.sort((a, b) => a - b);
	if (num === 1) return [min, max];
	const limits = [];
	if (mode.substr(0, 1) === "c") {
		limits.push(min);
		limits.push(max);
	}
	if (mode.substr(0, 1) === "e") {
		limits.push(min);
		for (let i = 1; i < num; i++) limits.push(min + i / num * (max - min));
		limits.push(max);
	} else if (mode.substr(0, 1) === "l") {
		if (min <= 0) throw new Error("Logarithmic scales are only possible for values > 0");
		const min_log = Math.LOG10E * log$1(min);
		const max_log = Math.LOG10E * log$1(max);
		limits.push(min);
		for (let i = 1; i < num; i++) limits.push(pow$1(10, min_log + i / num * (max_log - min_log)));
		limits.push(max);
	} else if (mode.substr(0, 1) === "q") {
		limits.push(min);
		for (let i = 1; i < num; i++) {
			const p = (values.length - 1) * i / num;
			const pb = floor(p);
			if (pb === p) limits.push(values[pb]);
			else {
				const pr = p - pb;
				limits.push(values[pb] * (1 - pr) + values[pb + 1] * pr);
			}
		}
		limits.push(max);
	} else if (mode.substr(0, 1) === "k") {
		let cluster;
		const n = values.length;
		const assignments = new Array(n);
		const clusterSizes = new Array(num);
		let repeat = true;
		let nb_iters = 0;
		let centroids = null;
		centroids = [];
		centroids.push(min);
		for (let i = 1; i < num; i++) centroids.push(min + i / num * (max - min));
		centroids.push(max);
		while (repeat) {
			for (let j = 0; j < num; j++) clusterSizes[j] = 0;
			for (let i = 0; i < n; i++) {
				const value = values[i];
				let mindist = Number.MAX_VALUE;
				let best;
				for (let j = 0; j < num; j++) {
					const dist = abs$1(centroids[j] - value);
					if (dist < mindist) {
						mindist = dist;
						best = j;
					}
					clusterSizes[best]++;
					assignments[i] = best;
				}
			}
			const newCentroids = new Array(num);
			for (let j = 0; j < num; j++) newCentroids[j] = null;
			for (let i = 0; i < n; i++) {
				cluster = assignments[i];
				if (newCentroids[cluster] === null) newCentroids[cluster] = values[i];
				else newCentroids[cluster] += values[i];
			}
			for (let j = 0; j < num; j++) newCentroids[j] *= 1 / clusterSizes[j];
			repeat = false;
			for (let j = 0; j < num; j++) if (newCentroids[j] !== centroids[j]) {
				repeat = true;
				break;
			}
			centroids = newCentroids;
			nb_iters++;
			if (nb_iters > 200) repeat = false;
		}
		const kClusters = {};
		for (let j = 0; j < num; j++) kClusters[j] = [];
		for (let i = 0; i < n; i++) {
			cluster = assignments[i];
			kClusters[cluster].push(values[i]);
		}
		let tmpKMeansBreaks = [];
		for (let j = 0; j < num; j++) {
			tmpKMeansBreaks.push(kClusters[j][0]);
			tmpKMeansBreaks.push(kClusters[j][kClusters[j].length - 1]);
		}
		tmpKMeansBreaks = tmpKMeansBreaks.sort((a, b) => a - b);
		limits.push(tmpKMeansBreaks[0]);
		for (let i = 1; i < tmpKMeansBreaks.length; i += 2) {
			const v = tmpKMeansBreaks[i];
			if (!isNaN(v) && limits.indexOf(v) === -1) limits.push(v);
		}
	}
	return limits;
}
//#endregion
//#region node_modules/chroma-js/src/utils/contrast.js
var contrast_default = (a, b) => {
	a = new Color(a);
	b = new Color(b);
	const l1 = a.luminance();
	const l2 = b.luminance();
	return l1 > l2 ? (l1 + .05) / (l2 + .05) : (l2 + .05) / (l1 + .05);
};
//#endregion
//#region node_modules/chroma-js/src/utils/contrastAPCA.js
/**
* @license
*
* The APCA contrast prediction algorithm is based of the formulas published
* in the APCA-1.0.98G specification by Myndex. The specification is available at:
* https://raw.githubusercontent.com/Myndex/apca-w3/master/images/APCAw3_0.1.17_APCA0.0.98G.svg
*
* Note that the APCA implementation is still beta, so please update to
* future versions of chroma.js when they become available.
*
* You can read more about the APCA Readability Criterion at
* https://readtech.org/ARC/
*/
var W_offset = .027;
var P_in = 5e-4;
var P_out = .1;
var R_scale = 1.14;
var B_threshold = .022;
var B_exp = 1.414;
var contrastAPCA_default = (text, bg) => {
	text = new Color(text);
	bg = new Color(bg);
	if (text.alpha() < 1) text = mix_default(bg, text, text.alpha(), "rgb");
	const l_text = lum(...text.rgb());
	const l_bg = lum(...bg.rgb());
	const Y_text = l_text >= B_threshold ? l_text : l_text + Math.pow(B_threshold - l_text, B_exp);
	const Y_bg = l_bg >= B_threshold ? l_bg : l_bg + Math.pow(B_threshold - l_bg, B_exp);
	const S_norm = Math.pow(Y_bg, .56) - Math.pow(Y_text, .57);
	const S_rev = Math.pow(Y_bg, .65) - Math.pow(Y_text, .62);
	const C = Math.abs(Y_bg - Y_text) < P_in ? 0 : Y_text < Y_bg ? S_norm * R_scale : S_rev * R_scale;
	return (Math.abs(C) < P_out ? 0 : C > 0 ? C - W_offset : C + W_offset) * 100;
};
function lum(r, g, b) {
	return .2126729 * Math.pow(r / 255, 2.4) + .7151522 * Math.pow(g / 255, 2.4) + .072175 * Math.pow(b / 255, 2.4);
}
//#endregion
//#region node_modules/chroma-js/src/utils/delta-e.js
var { sqrt, pow, min, max: max$1, atan2, abs, cos, sin, exp, PI } = Math;
function delta_e_default(a, b, Kl = 1, Kc = 1, Kh = 1) {
	var rad2deg = function(rad) {
		return 360 * rad / (2 * PI);
	};
	var deg2rad = function(deg) {
		return 2 * PI * deg / 360;
	};
	a = new Color(a);
	b = new Color(b);
	const [L1, a1, b1] = Array.from(a.lab());
	const [L2, a2, b2] = Array.from(b.lab());
	const avgL = (L1 + L2) / 2;
	const avgC = (sqrt(pow(a1, 2) + pow(b1, 2)) + sqrt(pow(a2, 2) + pow(b2, 2))) / 2;
	const G = .5 * (1 - sqrt(pow(avgC, 7) / (pow(avgC, 7) + pow(25, 7))));
	const a1p = a1 * (1 + G);
	const a2p = a2 * (1 + G);
	const C1p = sqrt(pow(a1p, 2) + pow(b1, 2));
	const C2p = sqrt(pow(a2p, 2) + pow(b2, 2));
	const avgCp = (C1p + C2p) / 2;
	const arctan1 = rad2deg(atan2(b1, a1p));
	const arctan2 = rad2deg(atan2(b2, a2p));
	const h1p = arctan1 >= 0 ? arctan1 : arctan1 + 360;
	const h2p = arctan2 >= 0 ? arctan2 : arctan2 + 360;
	const avgHp = abs(h1p - h2p) > 180 ? (h1p + h2p + 360) / 2 : (h1p + h2p) / 2;
	const T = 1 - .17 * cos(deg2rad(avgHp - 30)) + .24 * cos(deg2rad(2 * avgHp)) + .32 * cos(deg2rad(3 * avgHp + 6)) - .2 * cos(deg2rad(4 * avgHp - 63));
	let deltaHp = h2p - h1p;
	deltaHp = abs(deltaHp) <= 180 ? deltaHp : h2p <= h1p ? deltaHp + 360 : deltaHp - 360;
	deltaHp = 2 * sqrt(C1p * C2p) * sin(deg2rad(deltaHp) / 2);
	const deltaL = L2 - L1;
	const deltaCp = C2p - C1p;
	const sl = 1 + .015 * pow(avgL - 50, 2) / sqrt(20 + pow(avgL - 50, 2));
	const sc = 1 + .045 * avgCp;
	const sh = 1 + .015 * avgCp * T;
	const deltaTheta = 30 * exp(-pow((avgHp - 275) / 25, 2));
	const Rt = -(2 * sqrt(pow(avgCp, 7) / (pow(avgCp, 7) + pow(25, 7)))) * sin(2 * deg2rad(deltaTheta));
	return max$1(0, min(100, sqrt(pow(deltaL / (Kl * sl), 2) + pow(deltaCp / (Kc * sc), 2) + pow(deltaHp / (Kh * sh), 2) + Rt * (deltaCp / (Kc * sc)) * (deltaHp / (Kh * sh)))));
}
//#endregion
//#region node_modules/chroma-js/src/utils/distance.js
function distance_default(a, b, mode = "lab") {
	a = new Color(a);
	b = new Color(b);
	const l1 = a.get(mode);
	const l2 = b.get(mode);
	let sum_sq = 0;
	for (let i in l1) {
		const d = (l1[i] || 0) - (l2[i] || 0);
		sum_sq += d * d;
	}
	return Math.sqrt(sum_sq);
}
//#endregion
//#region node_modules/chroma-js/src/utils/valid.js
var valid_default = (...args) => {
	try {
		new Color(...args);
		return true;
	} catch (e) {
		return false;
	}
};
//#endregion
//#region node_modules/chroma-js/src/utils/scales.js
var scales_default = {
	cool() {
		return scale_default([chroma.hsl(180, 1, .9), chroma.hsl(250, .7, .4)]);
	},
	hot() {
		return scale_default([
			"#000",
			"#f00",
			"#ff0",
			"#fff"
		], [
			0,
			.25,
			.75,
			1
		]).mode("rgb");
	}
};
//#endregion
//#region node_modules/chroma-js/src/colors/colorbrewer.js
/**
ColorBrewer colors for chroma.js

Copyright (c) 2002 Cynthia Brewer, Mark Harrower, and The
Pennsylvania State University.

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at
http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software distributed
under the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR
CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
*/
var colorbrewer = {
	OrRd: [
		"#fff7ec",
		"#fee8c8",
		"#fdd49e",
		"#fdbb84",
		"#fc8d59",
		"#ef6548",
		"#d7301f",
		"#b30000",
		"#7f0000"
	],
	PuBu: [
		"#fff7fb",
		"#ece7f2",
		"#d0d1e6",
		"#a6bddb",
		"#74a9cf",
		"#3690c0",
		"#0570b0",
		"#045a8d",
		"#023858"
	],
	BuPu: [
		"#f7fcfd",
		"#e0ecf4",
		"#bfd3e6",
		"#9ebcda",
		"#8c96c6",
		"#8c6bb1",
		"#88419d",
		"#810f7c",
		"#4d004b"
	],
	Oranges: [
		"#fff5eb",
		"#fee6ce",
		"#fdd0a2",
		"#fdae6b",
		"#fd8d3c",
		"#f16913",
		"#d94801",
		"#a63603",
		"#7f2704"
	],
	BuGn: [
		"#f7fcfd",
		"#e5f5f9",
		"#ccece6",
		"#99d8c9",
		"#66c2a4",
		"#41ae76",
		"#238b45",
		"#006d2c",
		"#00441b"
	],
	YlOrBr: [
		"#ffffe5",
		"#fff7bc",
		"#fee391",
		"#fec44f",
		"#fe9929",
		"#ec7014",
		"#cc4c02",
		"#993404",
		"#662506"
	],
	YlGn: [
		"#ffffe5",
		"#f7fcb9",
		"#d9f0a3",
		"#addd8e",
		"#78c679",
		"#41ab5d",
		"#238443",
		"#006837",
		"#004529"
	],
	Reds: [
		"#fff5f0",
		"#fee0d2",
		"#fcbba1",
		"#fc9272",
		"#fb6a4a",
		"#ef3b2c",
		"#cb181d",
		"#a50f15",
		"#67000d"
	],
	RdPu: [
		"#fff7f3",
		"#fde0dd",
		"#fcc5c0",
		"#fa9fb5",
		"#f768a1",
		"#dd3497",
		"#ae017e",
		"#7a0177",
		"#49006a"
	],
	Greens: [
		"#f7fcf5",
		"#e5f5e0",
		"#c7e9c0",
		"#a1d99b",
		"#74c476",
		"#41ab5d",
		"#238b45",
		"#006d2c",
		"#00441b"
	],
	YlGnBu: [
		"#ffffd9",
		"#edf8b1",
		"#c7e9b4",
		"#7fcdbb",
		"#41b6c4",
		"#1d91c0",
		"#225ea8",
		"#253494",
		"#081d58"
	],
	Purples: [
		"#fcfbfd",
		"#efedf5",
		"#dadaeb",
		"#bcbddc",
		"#9e9ac8",
		"#807dba",
		"#6a51a3",
		"#54278f",
		"#3f007d"
	],
	GnBu: [
		"#f7fcf0",
		"#e0f3db",
		"#ccebc5",
		"#a8ddb5",
		"#7bccc4",
		"#4eb3d3",
		"#2b8cbe",
		"#0868ac",
		"#084081"
	],
	Greys: [
		"#ffffff",
		"#f0f0f0",
		"#d9d9d9",
		"#bdbdbd",
		"#969696",
		"#737373",
		"#525252",
		"#252525",
		"#000000"
	],
	YlOrRd: [
		"#ffffcc",
		"#ffeda0",
		"#fed976",
		"#feb24c",
		"#fd8d3c",
		"#fc4e2a",
		"#e31a1c",
		"#bd0026",
		"#800026"
	],
	PuRd: [
		"#f7f4f9",
		"#e7e1ef",
		"#d4b9da",
		"#c994c7",
		"#df65b0",
		"#e7298a",
		"#ce1256",
		"#980043",
		"#67001f"
	],
	Blues: [
		"#f7fbff",
		"#deebf7",
		"#c6dbef",
		"#9ecae1",
		"#6baed6",
		"#4292c6",
		"#2171b5",
		"#08519c",
		"#08306b"
	],
	PuBuGn: [
		"#fff7fb",
		"#ece2f0",
		"#d0d1e6",
		"#a6bddb",
		"#67a9cf",
		"#3690c0",
		"#02818a",
		"#016c59",
		"#014636"
	],
	Viridis: [
		"#440154",
		"#482777",
		"#3f4a8a",
		"#31678e",
		"#26838f",
		"#1f9d8a",
		"#6cce5a",
		"#b6de2b",
		"#fee825"
	],
	Spectral: [
		"#9e0142",
		"#d53e4f",
		"#f46d43",
		"#fdae61",
		"#fee08b",
		"#ffffbf",
		"#e6f598",
		"#abdda4",
		"#66c2a5",
		"#3288bd",
		"#5e4fa2"
	],
	RdYlGn: [
		"#a50026",
		"#d73027",
		"#f46d43",
		"#fdae61",
		"#fee08b",
		"#ffffbf",
		"#d9ef8b",
		"#a6d96a",
		"#66bd63",
		"#1a9850",
		"#006837"
	],
	RdBu: [
		"#67001f",
		"#b2182b",
		"#d6604d",
		"#f4a582",
		"#fddbc7",
		"#f7f7f7",
		"#d1e5f0",
		"#92c5de",
		"#4393c3",
		"#2166ac",
		"#053061"
	],
	PiYG: [
		"#8e0152",
		"#c51b7d",
		"#de77ae",
		"#f1b6da",
		"#fde0ef",
		"#f7f7f7",
		"#e6f5d0",
		"#b8e186",
		"#7fbc41",
		"#4d9221",
		"#276419"
	],
	PRGn: [
		"#40004b",
		"#762a83",
		"#9970ab",
		"#c2a5cf",
		"#e7d4e8",
		"#f7f7f7",
		"#d9f0d3",
		"#a6dba0",
		"#5aae61",
		"#1b7837",
		"#00441b"
	],
	RdYlBu: [
		"#a50026",
		"#d73027",
		"#f46d43",
		"#fdae61",
		"#fee090",
		"#ffffbf",
		"#e0f3f8",
		"#abd9e9",
		"#74add1",
		"#4575b4",
		"#313695"
	],
	BrBG: [
		"#543005",
		"#8c510a",
		"#bf812d",
		"#dfc27d",
		"#f6e8c3",
		"#f5f5f5",
		"#c7eae5",
		"#80cdc1",
		"#35978f",
		"#01665e",
		"#003c30"
	],
	RdGy: [
		"#67001f",
		"#b2182b",
		"#d6604d",
		"#f4a582",
		"#fddbc7",
		"#ffffff",
		"#e0e0e0",
		"#bababa",
		"#878787",
		"#4d4d4d",
		"#1a1a1a"
	],
	PuOr: [
		"#7f3b08",
		"#b35806",
		"#e08214",
		"#fdb863",
		"#fee0b6",
		"#f7f7f7",
		"#d8daeb",
		"#b2abd2",
		"#8073ac",
		"#542788",
		"#2d004b"
	],
	Set2: [
		"#66c2a5",
		"#fc8d62",
		"#8da0cb",
		"#e78ac3",
		"#a6d854",
		"#ffd92f",
		"#e5c494",
		"#b3b3b3"
	],
	Accent: [
		"#7fc97f",
		"#beaed4",
		"#fdc086",
		"#ffff99",
		"#386cb0",
		"#f0027f",
		"#bf5b17",
		"#666666"
	],
	Set1: [
		"#e41a1c",
		"#377eb8",
		"#4daf4a",
		"#984ea3",
		"#ff7f00",
		"#ffff33",
		"#a65628",
		"#f781bf",
		"#999999"
	],
	Set3: [
		"#8dd3c7",
		"#ffffb3",
		"#bebada",
		"#fb8072",
		"#80b1d3",
		"#fdb462",
		"#b3de69",
		"#fccde5",
		"#d9d9d9",
		"#bc80bd",
		"#ccebc5",
		"#ffed6f"
	],
	Dark2: [
		"#1b9e77",
		"#d95f02",
		"#7570b3",
		"#e7298a",
		"#66a61e",
		"#e6ab02",
		"#a6761d",
		"#666666"
	],
	Paired: [
		"#a6cee3",
		"#1f78b4",
		"#b2df8a",
		"#33a02c",
		"#fb9a99",
		"#e31a1c",
		"#fdbf6f",
		"#ff7f00",
		"#cab2d6",
		"#6a3d9a",
		"#ffff99",
		"#b15928"
	],
	Pastel2: [
		"#b3e2cd",
		"#fdcdac",
		"#cbd5e8",
		"#f4cae4",
		"#e6f5c9",
		"#fff2ae",
		"#f1e2cc",
		"#cccccc"
	],
	Pastel1: [
		"#fbb4ae",
		"#b3cde3",
		"#ccebc5",
		"#decbe4",
		"#fed9a6",
		"#ffffcc",
		"#e5d8bd",
		"#fddaec",
		"#f2f2f2"
	]
};
var colorbrewerTypes = Object.keys(colorbrewer);
var typeMap = new Map(colorbrewerTypes.map((key) => [key.toLowerCase(), key]));
var colorbrewerProxy = typeof Proxy === "function" ? new Proxy(colorbrewer, {
	get(target, prop) {
		const lower = prop.toLowerCase();
		if (typeMap.has(lower)) return target[typeMap.get(lower)];
	},
	getOwnPropertyNames() {
		return Object.getOwnPropertyNames(colorbrewerTypes);
	}
}) : colorbrewer;
//#endregion
//#region node_modules/chroma-js/src/io/cmyk/cmyk2rgb.js
var cmyk2rgb = (...args) => {
	args = unpack_default(args, "cmyk");
	const [c, m, y, k] = args;
	const alpha = args.length > 4 ? args[4] : 1;
	if (k === 1) return [
		0,
		0,
		0,
		alpha
	];
	return [
		c >= 1 ? 0 : 255 * (1 - c) * (1 - k),
		m >= 1 ? 0 : 255 * (1 - m) * (1 - k),
		y >= 1 ? 0 : 255 * (1 - y) * (1 - k),
		alpha
	];
};
//#endregion
//#region node_modules/chroma-js/src/io/cmyk/rgb2cmyk.js
var { max } = Math;
var rgb2cmyk = (...args) => {
	let [r, g, b] = unpack_default(args, "rgb");
	r = r / 255;
	g = g / 255;
	b = b / 255;
	const k = 1 - max(r, max(g, b));
	const f = k < 1 ? 1 / (1 - k) : 0;
	return [
		(1 - r - k) * f,
		(1 - g - k) * f,
		(1 - b - k) * f,
		k
	];
};
//#endregion
//#region node_modules/chroma-js/src/io/cmyk/index.js
Color.prototype.cmyk = function() {
	return rgb2cmyk(this._rgb);
};
var cmyk = (...args) => new Color(...args, "cmyk");
Object.assign(chroma, { cmyk });
input_default.format.cmyk = cmyk2rgb;
input_default.autodetect.push({
	p: 2,
	test: (...args) => {
		args = unpack_default(args, "cmyk");
		if (type_default(args) === "array" && args.length === 4) return "cmyk";
	}
});
//#endregion
//#region node_modules/chroma-js/src/io/css/hsl2css.js
var hsl2css = (...args) => {
	const hsla = unpack_default(args, "hsla");
	let mode = last_default(args) || "lsa";
	hsla[0] = rnd2(hsla[0] || 0) + "deg";
	hsla[1] = rnd2(hsla[1] * 100) + "%";
	hsla[2] = rnd2(hsla[2] * 100) + "%";
	if (mode === "hsla" || hsla.length > 3 && hsla[3] < 1) {
		hsla[3] = "/ " + (hsla.length > 3 ? hsla[3] : 1);
		mode = "hsla";
	} else hsla.length = 3;
	return `${mode.substr(0, 3)}(${hsla.join(" ")})`;
};
//#endregion
//#region node_modules/chroma-js/src/io/css/lab2css.js
var lab2css = (...args) => {
	const laba = unpack_default(args, "lab");
	let mode = last_default(args) || "lab";
	laba[0] = rnd2(laba[0]) + "%";
	laba[1] = rnd2(laba[1]);
	laba[2] = rnd2(laba[2]);
	if (mode === "laba" || laba.length > 3 && laba[3] < 1) laba[3] = "/ " + (laba.length > 3 ? laba[3] : 1);
	else laba.length = 3;
	return `lab(${laba.join(" ")})`;
};
//#endregion
//#region node_modules/chroma-js/src/io/css/lch2css.js
var lch2css = (...args) => {
	const lcha = unpack_default(args, "lch");
	let mode = last_default(args) || "lab";
	lcha[0] = rnd2(lcha[0]) + "%";
	lcha[1] = rnd2(lcha[1]);
	lcha[2] = isNaN(lcha[2]) ? "none" : rnd2(lcha[2]) + "deg";
	if (mode === "lcha" || lcha.length > 3 && lcha[3] < 1) lcha[3] = "/ " + (lcha.length > 3 ? lcha[3] : 1);
	else lcha.length = 3;
	return `lch(${lcha.join(" ")})`;
};
//#endregion
//#region node_modules/chroma-js/src/io/css/oklab2css.js
var oklab2css = (...args) => {
	const laba = unpack_default(args, "lab");
	laba[0] = rnd2(laba[0] * 100) + "%";
	laba[1] = rnd3(laba[1]);
	laba[2] = rnd3(laba[2]);
	if (laba.length > 3 && laba[3] < 1) laba[3] = "/ " + (laba.length > 3 ? laba[3] : 1);
	else laba.length = 3;
	return `oklab(${laba.join(" ")})`;
};
//#endregion
//#region node_modules/chroma-js/src/io/oklch/rgb2oklch.js
var rgb2oklch = (...args) => {
	const [r, g, b, ...rest] = unpack_default(args, "rgb");
	const [l, a, b_] = rgb2oklab(r, g, b);
	const [L, c, h] = lab2lch(l, a, b_);
	return [
		L,
		c,
		h,
		...rest.length > 0 && rest[0] < 1 ? [rest[0]] : []
	];
};
//#endregion
//#region node_modules/chroma-js/src/io/css/oklch2css.js
var oklch2css = (...args) => {
	const lcha = unpack_default(args, "lch");
	lcha[0] = rnd2(lcha[0] * 100) + "%";
	lcha[1] = rnd3(lcha[1]);
	lcha[2] = isNaN(lcha[2]) ? "none" : rnd2(lcha[2]) + "deg";
	if (lcha.length > 3 && lcha[3] < 1) lcha[3] = "/ " + (lcha.length > 3 ? lcha[3] : 1);
	else lcha.length = 3;
	return `oklch(${lcha.join(" ")})`;
};
//#endregion
//#region node_modules/chroma-js/src/io/css/rgb2css.js
var { round: round$2 } = Math;
var rgb2css = (...args) => {
	const rgba = unpack_default(args, "rgba");
	let mode = last_default(args) || "rgb";
	if (mode.substr(0, 3) === "hsl") return hsl2css(rgb2hsl$1(rgba), mode);
	if (mode.substr(0, 3) === "lab") {
		const prevWhitePoint = getLabWhitePoint();
		setLabWhitePoint("d50");
		const cssColor = lab2css(rgb2lab(rgba), mode);
		setLabWhitePoint(prevWhitePoint);
		return cssColor;
	}
	if (mode.substr(0, 3) === "lch") {
		const prevWhitePoint = getLabWhitePoint();
		setLabWhitePoint("d50");
		const cssColor = lch2css(rgb2lch(rgba), mode);
		setLabWhitePoint(prevWhitePoint);
		return cssColor;
	}
	if (mode.substr(0, 5) === "oklab") return oklab2css(rgb2oklab(rgba));
	if (mode.substr(0, 5) === "oklch") return oklch2css(rgb2oklch(rgba));
	rgba[0] = round$2(rgba[0]);
	rgba[1] = round$2(rgba[1]);
	rgba[2] = round$2(rgba[2]);
	if (mode === "rgba" || rgba.length > 3 && rgba[3] < 1) {
		rgba[3] = "/ " + (rgba.length > 3 ? rgba[3] : 1);
		mode = "rgba";
	}
	return `${mode.substr(0, 3)}(${rgba.slice(0, mode === "rgb" ? 3 : 4).join(" ")})`;
};
//#endregion
//#region node_modules/chroma-js/src/io/oklch/oklch2rgb.js
var oklch2rgb = (...args) => {
	args = unpack_default(args, "lch");
	const [l, c, h, ...rest] = args;
	const [L, a, b_] = lch2lab(l, c, h);
	const [r, g, b] = oklab2rgb(L, a, b_);
	return [
		r,
		g,
		b,
		...rest.length > 0 && rest[0] < 1 ? [rest[0]] : []
	];
};
//#endregion
//#region node_modules/chroma-js/src/io/css/css2rgb.js
var INT_OR_PCT = /((?:-?\d+)|(?:-?\d+(?:\.\d+)?)%|none)/.source;
var FLOAT_OR_PCT = /((?:-?(?:\d+(?:\.\d*)?|\.\d+)%?)|none)/.source;
var PCT = /((?:-?(?:\d+(?:\.\d*)?|\.\d+)%)|none)/.source;
var RE_S = /\s*/.source;
var SEP = /\s+/.source;
var COMMA = /\s*,\s*/.source;
var ANLGE = /((?:-?(?:\d+(?:\.\d*)?|\.\d+)(?:deg)?)|none)/.source;
var ALPHA = /\s*(?:\/\s*((?:[01]|[01]?\.\d+)|\d+(?:\.\d+)?%))?/.source;
var RE_RGB = new RegExp("^rgba?\\(" + RE_S + [
	INT_OR_PCT,
	INT_OR_PCT,
	INT_OR_PCT
].join(SEP) + ALPHA + "\\)$");
var RE_RGB_LEGACY = new RegExp("^rgb\\(" + RE_S + [
	INT_OR_PCT,
	INT_OR_PCT,
	INT_OR_PCT
].join(COMMA) + RE_S + "\\)$");
var RE_RGBA_LEGACY = new RegExp("^rgba\\(" + RE_S + [
	INT_OR_PCT,
	INT_OR_PCT,
	INT_OR_PCT,
	FLOAT_OR_PCT
].join(COMMA) + RE_S + "\\)$");
var RE_HSL = new RegExp("^hsla?\\(" + RE_S + [
	ANLGE,
	PCT,
	PCT
].join(SEP) + ALPHA + "\\)$");
var RE_HSL_LEGACY = new RegExp("^hsl?\\(" + RE_S + [
	ANLGE,
	PCT,
	PCT
].join(COMMA) + RE_S + "\\)$");
var RE_HSLA_LEGACY = /^hsla\(\s*(-?\d+(?:\.\d+)?),\s*(-?\d+(?:\.\d+)?)%\s*,\s*(-?\d+(?:\.\d+)?)%\s*,\s*([01]|[01]?\.\d+)\)$/;
var RE_LAB = new RegExp("^lab\\(" + RE_S + [
	FLOAT_OR_PCT,
	FLOAT_OR_PCT,
	FLOAT_OR_PCT
].join(SEP) + ALPHA + "\\)$");
var RE_LCH = new RegExp("^lch\\(" + RE_S + [
	FLOAT_OR_PCT,
	FLOAT_OR_PCT,
	ANLGE
].join(SEP) + ALPHA + "\\)$");
var RE_OKLAB = new RegExp("^oklab\\(" + RE_S + [
	FLOAT_OR_PCT,
	FLOAT_OR_PCT,
	FLOAT_OR_PCT
].join(SEP) + ALPHA + "\\)$");
var RE_OKLCH = new RegExp("^oklch\\(" + RE_S + [
	FLOAT_OR_PCT,
	FLOAT_OR_PCT,
	ANLGE
].join(SEP) + ALPHA + "\\)$");
var { round: round$1 } = Math;
var roundRGB = (rgb) => {
	return rgb.map((v, i) => i <= 2 ? limit_default(round$1(v), 0, 255) : v);
};
var percentToAbsolute = (pct, min = 0, max = 100, signed = false) => {
	if (typeof pct === "string" && pct.endsWith("%")) {
		pct = parseFloat(pct.substring(0, pct.length - 1)) / 100;
		if (signed) pct = min + (pct + 1) * .5 * (max - min);
		else pct = min + pct * (max - min);
	}
	return +pct;
};
var noneToValue = (v, noneValue) => {
	return v === "none" ? noneValue : v;
};
var css2rgb = (css) => {
	css = css.toLowerCase().trim();
	if (css === "transparent") return [
		0,
		0,
		0,
		0
	];
	let m;
	if (input_default.format.named) try {
		return input_default.format.named(css);
	} catch (e) {}
	if ((m = css.match(RE_RGB)) || (m = css.match(RE_RGB_LEGACY))) {
		let rgb = m.slice(1, 4);
		for (let i = 0; i < 3; i++) rgb[i] = +percentToAbsolute(noneToValue(rgb[i], 0), 0, 255);
		rgb = roundRGB(rgb);
		const alpha = m[4] !== void 0 ? +percentToAbsolute(m[4], 0, 1) : 1;
		rgb[3] = alpha;
		return rgb;
	}
	if (m = css.match(RE_RGBA_LEGACY)) {
		const rgb = m.slice(1, 5);
		for (let i = 0; i < 4; i++) rgb[i] = +percentToAbsolute(rgb[i], 0, 255);
		return rgb;
	}
	if ((m = css.match(RE_HSL)) || (m = css.match(RE_HSL_LEGACY))) {
		const hsl = m.slice(1, 4);
		hsl[0] = +noneToValue(hsl[0].replace("deg", ""), 0);
		hsl[1] = +percentToAbsolute(noneToValue(hsl[1], 0), 0, 100) * .01;
		hsl[2] = +percentToAbsolute(noneToValue(hsl[2], 0), 0, 100) * .01;
		const rgb = roundRGB(hsl2rgb(hsl));
		rgb[3] = m[4] !== void 0 ? +percentToAbsolute(m[4], 0, 1) : 1;
		return rgb;
	}
	if (m = css.match(RE_HSLA_LEGACY)) {
		const hsl = m.slice(1, 4);
		hsl[1] *= .01;
		hsl[2] *= .01;
		const rgb = hsl2rgb(hsl);
		for (let i = 0; i < 3; i++) rgb[i] = round$1(rgb[i]);
		rgb[3] = +m[4];
		return rgb;
	}
	if (m = css.match(RE_LAB)) {
		const lab = m.slice(1, 4);
		lab[0] = percentToAbsolute(noneToValue(lab[0], 0), 0, 100);
		lab[1] = percentToAbsolute(noneToValue(lab[1], 0), -125, 125, true);
		lab[2] = percentToAbsolute(noneToValue(lab[2], 0), -125, 125, true);
		const wp = getLabWhitePoint();
		setLabWhitePoint("d50");
		const rgb = roundRGB(lab2rgb(lab));
		setLabWhitePoint(wp);
		rgb[3] = m[4] !== void 0 ? +percentToAbsolute(m[4], 0, 1) : 1;
		return rgb;
	}
	if (m = css.match(RE_LCH)) {
		const lch = m.slice(1, 4);
		lch[0] = percentToAbsolute(lch[0], 0, 100);
		lch[1] = percentToAbsolute(noneToValue(lch[1], 0), 0, 150, false);
		lch[2] = +noneToValue(lch[2].replace("deg", ""), 0);
		const wp = getLabWhitePoint();
		setLabWhitePoint("d50");
		const rgb = roundRGB(lch2rgb(lch));
		setLabWhitePoint(wp);
		rgb[3] = m[4] !== void 0 ? +percentToAbsolute(m[4], 0, 1) : 1;
		return rgb;
	}
	if (m = css.match(RE_OKLAB)) {
		const oklab = m.slice(1, 4);
		oklab[0] = percentToAbsolute(noneToValue(oklab[0], 0), 0, 1);
		oklab[1] = percentToAbsolute(noneToValue(oklab[1], 0), -.4, .4, true);
		oklab[2] = percentToAbsolute(noneToValue(oklab[2], 0), -.4, .4, true);
		const rgb = roundRGB(oklab2rgb(oklab));
		rgb[3] = m[4] !== void 0 ? +percentToAbsolute(m[4], 0, 1) : 1;
		return rgb;
	}
	if (m = css.match(RE_OKLCH)) {
		const oklch = m.slice(1, 4);
		oklch[0] = percentToAbsolute(noneToValue(oklch[0], 0), 0, 1);
		oklch[1] = percentToAbsolute(noneToValue(oklch[1], 0), 0, .4, false);
		oklch[2] = +noneToValue(oklch[2].replace("deg", ""), 0);
		const rgb = roundRGB(oklch2rgb(oklch));
		rgb[3] = m[4] !== void 0 ? +percentToAbsolute(m[4], 0, 1) : 1;
		return rgb;
	}
};
css2rgb.test = (s) => {
	return RE_RGB.test(s) || RE_HSL.test(s) || RE_LAB.test(s) || RE_LCH.test(s) || RE_OKLAB.test(s) || RE_OKLCH.test(s) || RE_RGB_LEGACY.test(s) || RE_RGBA_LEGACY.test(s) || RE_HSL_LEGACY.test(s) || RE_HSLA_LEGACY.test(s) || s === "transparent";
};
//#endregion
//#region node_modules/chroma-js/src/io/css/index.js
Color.prototype.css = function(mode) {
	return rgb2css(this._rgb, mode);
};
var css = (...args) => new Color(...args, "css");
chroma.css = css;
input_default.format.css = css2rgb;
input_default.autodetect.push({
	p: 5,
	test: (h, ...rest) => {
		if (!rest.length && type_default(h) === "string" && css2rgb.test(h)) return "css";
	}
});
//#endregion
//#region node_modules/chroma-js/src/io/gl/index.js
input_default.format.gl = (...args) => {
	const rgb = unpack_default(args, "rgba");
	rgb[0] *= 255;
	rgb[1] *= 255;
	rgb[2] *= 255;
	return rgb;
};
var gl = (...args) => new Color(...args, "gl");
chroma.gl = gl;
Color.prototype.gl = function() {
	const rgb = this._rgb;
	return [
		rgb[0] / 255,
		rgb[1] / 255,
		rgb[2] / 255,
		rgb[3]
	];
};
//#endregion
//#region node_modules/chroma-js/src/io/hex/index.js
Color.prototype.hex = function(mode) {
	return rgb2hex(this._rgb, mode);
};
var hex = (...args) => new Color(...args, "hex");
chroma.hex = hex;
input_default.format.hex = hex2rgb;
input_default.autodetect.push({
	p: 4,
	test: (h, ...rest) => {
		if (!rest.length && type_default(h) === "string" && [
			3,
			4,
			5,
			6,
			7,
			8,
			9
		].indexOf(h.length) >= 0) return "hex";
	}
});
//#endregion
//#region node_modules/chroma-js/src/io/temp/temperature2rgb.js
var { log } = Math;
var temperature2rgb = (kelvin) => {
	const temp = kelvin / 100;
	let r, g, b;
	if (temp < 66) {
		r = 255;
		g = temp < 6 ? 0 : -155.25485562709179 - .44596950469579133 * (g = temp - 2) + 104.49216199393888 * log(g);
		b = temp < 20 ? 0 : -254.76935184120902 + .8274096064007395 * (b = temp - 10) + 115.67994401066147 * log(b);
	} else {
		r = 351.97690566805693 + .114206453784165 * (r = temp - 55) - 40.25366309332127 * log(r);
		g = 325.4494125711974 + .07943456536662342 * (g = temp - 50) - 28.0852963507957 * log(g);
		b = 255;
	}
	return [
		r,
		g,
		b,
		1
	];
};
//#endregion
//#region node_modules/chroma-js/src/io/temp/rgb2temperature.js
var { round } = Math;
var rgb2temperature = (...args) => {
	const rgb = unpack_default(args, "rgb");
	const r = rgb[0], b = rgb[2];
	let minTemp = 1e3;
	let maxTemp = 4e4;
	const eps = .4;
	let temp;
	while (maxTemp - minTemp > eps) {
		temp = (maxTemp + minTemp) * .5;
		const rgb = temperature2rgb(temp);
		if (rgb[2] / rgb[0] >= b / r) maxTemp = temp;
		else minTemp = temp;
	}
	return round(temp);
};
//#endregion
//#region node_modules/chroma-js/src/io/temp/index.js
Color.prototype.temp = Color.prototype.kelvin = Color.prototype.temperature = function() {
	return rgb2temperature(this._rgb);
};
var temp = (...args) => new Color(...args, "temp");
Object.assign(chroma, {
	temp,
	kelvin: temp,
	temperature: temp
});
input_default.format.temp = input_default.format.kelvin = input_default.format.temperature = temperature2rgb;
//#endregion
//#region node_modules/chroma-js/src/io/oklch/index.js
Color.prototype.oklch = function() {
	return rgb2oklch(this._rgb);
};
var oklch = (...args) => new Color(...args, "oklch");
Object.assign(chroma, { oklch });
input_default.format.oklch = oklch2rgb;
input_default.autodetect.push({
	p: 2,
	test: (...args) => {
		args = unpack_default(args, "oklch");
		if (type_default(args) === "array" && args.length === 3) return "oklch";
	}
});
//#endregion
//#region node_modules/chroma-js/index.js
Object.assign(chroma, {
	analyze,
	average: average_default,
	bezier: bezier_default,
	blend,
	brewer: colorbrewerProxy,
	Color,
	colors: w3cx11,
	contrast: contrast_default,
	contrastAPCA: contrastAPCA_default,
	cubehelix: cubehelix_default,
	deltaE: delta_e_default,
	distance: distance_default,
	input: input_default,
	interpolate: mix_default,
	limits,
	mix: mix_default,
	random: random_default,
	scale: scale_default,
	scales: scales_default,
	valid: valid_default
});
//#endregion
//#region src/utils/utils.ts
var _tmpIdCounter = -1e4;
function getTmpId() {
	return _tmpIdCounter--;
}
function isTag(type) {
	return type == PropertyType.tag || type == PropertyType.multi_tags;
}
new Set([PropertyType.number, PropertyType._id]);
var sleep = (m) => new Promise((r) => setTimeout(r, m));
function afterPaint() {
	return new Promise((resolve) => {
		if (typeof requestAnimationFrame !== "function" || typeof document === "undefined" || document.hidden) {
			setTimeout(resolve, 0);
			return;
		}
		requestAnimationFrame(() => setTimeout(resolve, 0));
	});
}
var EventEmitter = class {
	listeners;
	constructor() {
		this.listeners = [];
	}
	addListener(listener) {
		this.listeners.push(listener);
	}
	removeListener(listener) {
		const index = this.listeners.indexOf(listener);
		if (index !== -1) this.listeners.splice(index, 1);
	}
	emit(value) {
		for (const listener of this.listeners.slice()) try {
			listener(value);
		} catch (e) {
			console.error("[EventEmitter] listener failed", e);
		}
	}
	clear() {
		this.listeners.length = 0;
	}
};
function getTagChildren(tag, tags) {
	const res = [];
	const seen = /* @__PURE__ */ new Set();
	const stack = [tag];
	while (stack.length) {
		const t = stack.pop();
		if (!t || t.id === -999999999 || seen.has(t.id)) continue;
		seen.add(t.id);
		res.push(t.id);
		if (t.children) {
			for (const cId of t.children) if (cId != -999999999) stack.push(tags[cId]);
		}
	}
	return res;
}
function getTagParents(tag, tags) {
	const res = [];
	const seen = new Set([tag.id]);
	const stack = [...tag.effectiveParents ?? tag.parents ?? []];
	while (stack.length) {
		const pId = stack.pop();
		if (pId <= 0 || seen.has(pId)) continue;
		const parent = tags[pId];
		if (!parent || parent.id === -999999999) continue;
		seen.add(pId);
		res.push(pId);
		stack.push(...parent.effectiveParents ?? parent.parents ?? []);
	}
	return res;
}
function objValues(obj) {
	return Object.keys(obj).map((key) => obj[key]);
}
function deepCopy(source) {
	if (source === null || typeof source !== "object") return source;
	if (Array.isArray(source)) {
		const copy = [];
		for (const element of source) copy.push(deepCopy(element));
		return copy;
	}
	if (source instanceof Date) return new Date(source.getTime());
	if (source instanceof Map) {
		const copy = /* @__PURE__ */ new Map();
		source.forEach((value, key) => {
			copy.set(deepCopy(key), deepCopy(value));
		});
		return copy;
	}
	if (source instanceof Set) {
		const copy = /* @__PURE__ */ new Set();
		source.forEach((value) => {
			copy.add(deepCopy(value));
		});
		return copy;
	}
	const copy = {};
	for (const key in source) if (source.hasOwnProperty(key)) copy[key] = deepCopy(source[key]);
	return copy;
}
/** Wraps a refresh so calls never overlap: a call made while one runs (or within `minGapMs`
*  after it ended) schedules a single trailing run. Every caller's promise settles when a run
*  started after its call has finished. */
function coalesced(fn, minGapMs = 0) {
	let running = null;
	let pending = null;
	let lastEnd = 0;
	const run = async () => {
		const wait = lastEnd + minGapMs - Date.now();
		if (wait > 0) await sleep(wait);
		try {
			await fn();
		} finally {
			lastEnd = Date.now();
		}
	};
	return () => {
		if (pending) return pending;
		if (!running) {
			running = run().finally(() => {
				running = null;
			});
			return running;
		}
		pending = running.catch(() => {}).then(() => {
			pending = null;
			running = run().finally(() => {
				running = null;
			});
			return running;
		});
		return pending;
	};
}
//#endregion
//#region test/sync/stubs/tabStore.ts
function useTabStore() {
	return {
		init: async () => {},
		getMainTab: () => null,
		clear() {}
	};
}
//#endregion
//#region test/sync/stubs/panopticStore.ts
function usePanopticStore() {
	return { connectionState: { connectedProject: "test-project" } };
}
//#endregion
//#region test/sync/stubs/projectLoadStore.ts
function useProjectLoadStore() {
	return { track: async (_key, work) => work() };
}
//#endregion
//#region src/data/lib/fileRows.ts
/**
* The files of a project: where each content is. A content can have several files, or none. Its
* name, folder and path are those of its first file; a folder filter looks at all of them.
*/
var FileTable = class {
	slotOf = /* @__PURE__ */ new Map();
	folders = [];
	contents = [];
	names = [];
	created = [];
	dead = [];
	byContent = null;
	clear() {
		this.slotOf.clear();
		this.folders = [];
		this.contents = [];
		this.names = [];
		this.created = [];
		this.dead = [];
		this.byContent = null;
	}
	/** Add files, or replace the ones already there. Returns the contents they are, and were, of. */
	set(rows) {
		const touched = /* @__PURE__ */ new Set();
		for (let i = 0; i < rows.ids.length; i++) {
			let s = this.slotOf.get(rows.ids[i]);
			if (s === void 0) {
				s = this.contents.length;
				this.slotOf.set(rows.ids[i], s);
			} else touched.add(this.contents[s]);
			this.folders[s] = rows.folderIds[i];
			this.contents[s] = rows.contentIds[i];
			this.names[s] = rows.names[i];
			this.created[s] = rows.createdAt[i];
			this.dead[s] = false;
			touched.add(rows.contentIds[i]);
		}
		this.byContent = null;
		return touched;
	}
	/** Remove files. Returns the contents they were of. */
	remove(ids) {
		const touched = /* @__PURE__ */ new Set();
		for (const id of ids) {
			const s = this.slotOf.get(id);
			if (s === void 0 || this.dead[s]) continue;
			this.dead[s] = true;
			touched.add(this.contents[s]);
		}
		if (touched.size) this.byContent = null;
		return touched;
	}
	slots(contentId) {
		if (!this.byContent) {
			this.byContent = /* @__PURE__ */ new Map();
			for (let s = 0; s < this.contents.length; s++) {
				if (this.dead[s]) continue;
				const list = this.byContent.get(this.contents[s]);
				if (list) list.push(s);
				else this.byContent.set(this.contents[s], [s]);
			}
		}
		return this.byContent.get(contentId) ?? [];
	}
	foldersOf(contentId) {
		return this.slots(contentId).map((s) => this.folders[s]);
	}
	/** Every file of a content, the first one first. */
	filesOf(contentId) {
		return this.slots(contentId).map((s) => this.at(s));
	}
	firstOf(contentId) {
		const s = this.slots(contentId)[0];
		return s === void 0 ? null : this.at(s);
	}
	at(s) {
		return {
			folderId: this.folders[s],
			name: this.names[s],
			createdAt: this.created[s]
		};
	}
};
//#endregion
//#region src/data/lib/rowIndex.ts
/**
* Indexes between two kinds of rows. Pure functions over typed arrays, so they run headless in
* the test suite.
*
* - The parent index maps each instance slot to the slot of its cover (its first content) in the
*   content rows, and each subcontent slot to the slot of its content (-1: not there). A content
*   property on an instance row is read through it.
* - The reverse (the children of a content) walks the chains of the child rows.
*/
/**
* Does a property have values on rows of this kind? An instance has everything, the content
* properties being those of its cover. A content or a subcontent has no instance property, and
* the backend fills the built-in properties of the contents only.
*/
function propertyApplies(kind, prop) {
	if (kind === "instance") return true;
	if (prop.mode === PropertyMode.instance) return false;
	return kind === "content" || !prop.systemKey || isField(prop.id);
}
function isSkippedFilter(kind, f, properties) {
	if (f.isGroup) {
		const children = f.filters ?? [];
		return children.length > 0 && children.every((c) => isSkippedFilter(kind, c, properties));
	}
	const prop = properties[f.propertyId];
	return !!prop && !propertyApplies(kind, prop);
}
/** Child slot → slot of its parent, by the parent's id (-1: no such row). */
function buildParentIndex(parentKeys, n, slotOf) {
	const index = new Int32Array(n);
	for (let s = 0; s < n; s++) {
		const key = parentKeys[s];
		index[s] = key == null ? -1 : slotOf(key) ?? -1;
	}
	return index;
}
function buildChains(keys, n) {
	const head = /* @__PURE__ */ new Map();
	const next = new Int32Array(n);
	for (let s = n - 1; s >= 0; s--) {
		const key = keys[s];
		if (key == null || typeof key === "number" && isNaN(key)) {
			next[s] = -1;
			continue;
		}
		next[s] = head.get(key) ?? -1;
		head.set(key, s);
	}
	return {
		head,
		next
	};
}
function chainSlots(chains, key, skip) {
	const slots = [];
	for (let s = chains.head.get(key) ?? -1; s !== -1; s = chains.next[s]) if (!skip?.[s]) slots.push(s);
	return slots;
}
/** Selected child slots → the parent slots they point to (each once). */
function selectionUp(mask, n, parent, deleted) {
	const seen = /* @__PURE__ */ new Set();
	for (let s = 0; s < n; s++) {
		if (mask[s] !== 1 || deleted?.[s]) continue;
		const p = parent[s];
		if (p >= 0) seen.add(p);
	}
	return [...seen];
}
/** Selected parent slots → the slots of their children. */
function selectionDown(mask, n, parentIds, childrenOf, deleted) {
	const slots = [];
	for (let s = 0; s < n; s++) {
		if (mask[s] !== 1 || deleted?.[s]) continue;
		for (const c of childrenOf(parentIds[s])) slots.push(c);
	}
	return slots;
}
/**
* Carry a selection from one level to the other: a child level → its parent contents (`parent`,
* the parent index of the child rows), contents → all their children (`childrenOf`, on the child
* rows). The target selection is replaced and the source one cleared. Returns the number of
* rows selected on the target.
*/
function moveSelection(src, dst, up, parent, childrenOf, ns = "global") {
	const mask = src.selectionMask(ns);
	dst.ensureNamespace(ns);
	dst.clearSelection(ns);
	if (!mask) return 0;
	const slots = up ? selectionUp(mask, src.slotCount(), parent(), src.deletedMask()) : selectionDown(mask, src.slotCount(), src.instanceIds(), childrenOf, src.deletedMask());
	if (slots.length) dst.select(slots, ns);
	src.clearSelection(ns);
	return slots.length;
}
/**
* The moves a selection takes from one level to another, each between a child level and the
* contents: instance ↔ subcontent goes through the contents (instances → their covers → their
* subcontents, and back).
*/
function selectionPath(from, to) {
	if (from === to) return [];
	if (from === "content" || to === "content") return [{
		from,
		to
	}];
	return [{
		from,
		to: "content"
	}, {
		from: "content",
		to
	}];
}
//#endregion
//#region src/data/stores/columnStore.ts
var systemProps = {
	INSTANCE_ID: FieldId.id,
	HASH: FieldId.hash
};
/** Where the contents are: their name, folder, path and date come from it. */
var fileTable = new FileTable();
var filesReady = Promise.resolve();
function createRowStore(rowKind) {
	const slotMap = markRaw(/* @__PURE__ */ new Map());
	let slotCount = 0;
	let slotEpoch = 0;
	let deletedMask = new Uint8Array(0);
	const selectionMasks = markRaw(/* @__PURE__ */ new Map());
	selectionMasks.set("global", new Uint8Array(0));
	let instanceIds = new Int32Array(0);
	let hashes = [];
	let parents = new Int32Array(0);
	let boxes = new Float32Array(0);
	const imageIds = markRaw(/* @__PURE__ */ new Map());
	let parentChains = null;
	const isView = (propId) => rowKind !== "content" && propId !== FieldId.id && _propModes[propId] === PropertyMode.content && (rowKind === "instance" || isField(propId));
	let parentIndex = new Int32Array(0);
	let indexedRows = -1, indexedContents = -1;
	function coverIndex() {
		const contents = useContentColumnStore();
		if (indexedRows !== slotCount || indexedContents !== contents.slotCount()) {
			parentIndex = buildParentIndex(parents, slotCount, (c) => c > 0 ? contents.slotMap.get(c) : void 0);
			indexedRows = slotCount;
			indexedContents = contents.slotCount();
		}
		return parentIndex;
	}
	const columnData = markRaw({});
	const _propTypes = markRaw({});
	const _propModes = markRaw({});
	const _propSystem = markRaw({});
	const derivedColumns = markRaw({});
	const fullColumnStatus = /* @__PURE__ */ reactive({});
	const _fullColumnPromise = {};
	const columnProgress = /* @__PURE__ */ reactive({});
	const baseProgress = /* @__PURE__ */ reactive({
		loading: false,
		counter: 0,
		max: 0,
		phase: "waiting",
		startedAt: 0,
		receivedAt: 0
	});
	const onSelectionChange = new EventEmitter();
	const selectionVersions = /* @__PURE__ */ reactive({ global: 0 });
	const selectionVersion = computed(() => selectionVersions.global);
	const isReady = /* @__PURE__ */ ref(false);
	const imagesVersion = /* @__PURE__ */ ref(0);
	const instanceCount = /* @__PURE__ */ ref(0);
	function grow(added) {
		const oldSize = slotCount;
		const newSize = oldSize + added;
		const larger = (old, size) => {
			const next = new old.constructor(size);
			next.set(old);
			return next;
		};
		deletedMask = larger(deletedMask, newSize);
		for (const [ns, mask] of selectionMasks) selectionMasks.set(ns, larger(mask, newSize));
		instanceIds = larger(instanceIds, newSize);
		if (rowKind !== "content") parents = larger(parents, newSize).fill(-1, oldSize);
		if (rowKind === "subcontent") boxes = larger(boxes, newSize * 4);
		for (const propId of Object.keys(columnData).map(Number)) columnData[propId] = growColumn(columnData[propId], oldSize, newSize);
		slotCount = newSize;
	}
	/** Add rows, or replace the ones already there (a deleted row can come back). */
	function setRows(batches) {
		let added = 0;
		for (const b of batches) for (const id of b.ids) if (!slotMap.has(id)) added++;
		let next = slotCount;
		if (added) grow(added);
		for (const b of batches) for (let i = 0; i < b.ids.length; i++) {
			const id = b.ids[i];
			let s = slotMap.get(id);
			if (s === void 0) {
				s = next++;
				slotMap.set(id, s);
				instanceIds[s] = id;
			}
			deletedMask[s] = 0;
			if (rowKind === "content") hashes[s] = b.hashes[i];
			else if (rowKind === "subcontent") {
				const { parentIds, boxes: all } = b;
				parents[s] = parentIds[i];
				const box = all[i] ?? [
					0,
					0,
					1e4,
					1e4
				];
				for (let k = 0; k < 4; k++) boxes[4 * s + k] = box[k] / 1e4;
			} else {
				const { offsets, contentIds } = b;
				const from = offsets[i], to = offsets[i + 1];
				parents[s] = to > from ? contentIds[from] : -1;
				if (to - from > 1) imageIds.set(s, contentIds.slice(from, to));
				else imageIds.delete(s);
			}
		}
		parentChains = null;
		indexedRows = -1;
		instanceCount.value = slotCount;
		if (rowKind === "instance") imagesVersion.value++;
		for (const key of Object.keys(derivedColumns)) if (fullColumnStatus[Number(key)] === "loaded") fillDerived(Number(key), batches.flatMap((b) => b.ids));
	}
	/** Read every row of the kind. `ready`: what the rows need to be shown (their contents). */
	async function load(ready) {
		const epoch = slotEpoch;
		Object.assign(baseProgress, {
			loading: true,
			counter: 0,
			max: 0,
			phase: "waiting",
			startedAt: performance.now(),
			receivedAt: 0
		});
		const batches = [];
		await apiStreamRows(rowKind, (count) => {
			baseProgress.max = count;
			baseProgress.phase = "receiving";
			baseProgress.receivedAt = performance.now();
		}, (part) => {
			baseProgress.counter += part.ids.length;
			batches.push(part);
		});
		baseProgress.phase = "building";
		await nextTick();
		await new Promise((r) => setTimeout(r, 0));
		await ready;
		if (epoch !== slotEpoch) return;
		setRows(batches);
		baseProgress.counter = baseProgress.max;
		baseProgress.loading = false;
		isReady.value = true;
	}
	function getRawBuffer(propId) {
		if (propId === null || isView(propId)) return void 0;
		if (propId === FieldId.id) return instanceIds;
		if (propId === FieldId.hash) return hashes;
		const col = columnData[propId];
		if (!col) return void 0;
		return col.kind === "tag" ? col.sparse : col.data;
	}
	/**
	* The buffer of a column and the index to read it with: the value of slot s is
	* `buf[index ? index[s] : s]`. `index` is the parent index for a view; a slot whose content
	* has no row reads `buf[-1]`, undefined, the same as an empty cell.
	*/
	function rawColumn(propId) {
		if (isView(propId)) return {
			buf: useContentColumnStore().getRawBuffer(propId),
			index: coverIndex()
		};
		return {
			buf: getRawBuffer(propId),
			index: null
		};
	}
	function readSlot(propId, slot) {
		if (isView(propId)) {
			const c = coverIndex()[slot];
			return c === void 0 || c < 0 ? null : useContentColumnStore().readSlot(propId, c);
		}
		if (propId === FieldId.id) return instanceIds[slot];
		if (propId === FieldId.hash) return hashes[slot];
		const col = columnData[propId];
		if (!col) return void 0;
		switch (col.kind) {
			case "numeric": {
				const v = col.data[slot];
				if (isNaN(v)) return null;
				return _propTypes[propId] === PropertyType.date ? new Date(v) : v;
			}
			case "bool": return col.data[slot] === 255 ? null : col.data[slot] === 1;
			case "string": return col.data[slot];
			case "tag": return col.sparse[slot];
		}
	}
	function ensureColumn(propId) {
		return columnData[propId] ??= makeColumn(propertyKind(_propTypes[propId] ?? PropertyType.string), slotCount);
	}
	/** Write one cell of a column of these rows. A single tag comes as its id. */
	function writeSlot(propId, slot, value) {
		const col = ensureColumn(propId);
		switch (col.kind) {
			case "numeric":
				col.data[slot] = value == null ? NaN : _propTypes[propId] === PropertyType.date ? new Date(value).getTime() : Number(value);
				break;
			case "bool":
				col.data[slot] = value == null ? 255 : value ? 1 : 0;
				break;
			case "string":
				col.data[slot] = value ?? null;
				break;
			case "tag":
				col.sparse[slot] = Array.isArray(value) ? value.length ? value : null : value != null ? [value] : null;
				col.csr = void 0;
				break;
		}
	}
	function registerProperty(prop) {
		_propTypes[prop.id] = prop.type;
		_propModes[prop.id] = prop.mode;
		if (prop.systemKey) _propSystem[prop.id] = prop.systemKey;
		fullColumnStatus[prop.id] ??= prop.id === FieldId.id || prop.id === FieldId.hash ? "loaded" : "empty";
	}
	function registerDerived(propId, column) {
		derivedColumns[propId] = column;
	}
	function fillDerived(propId, ids) {
		const read = derivedColumns[propId].build();
		if (!ids) {
			for (let s = 0; s < slotCount; s++) writeSlot(propId, s, read(s));
			return;
		}
		for (const id of ids) {
			const s = slotMap.get(id);
			if (s !== void 0) writeSlot(propId, s, read(s));
		}
	}
	/** Fill again the loaded derived columns, for every row or for some. */
	function refreshDerived(ids) {
		for (const propId of Object.keys(derivedColumns).map(Number)) if (fullColumnStatus[propId] === "loaded") fillDerived(propId, ids);
	}
	/** Subcontent rows: the box of a slot (fractions of the image), or null. */
	function boxOf(slot) {
		if (rowKind !== "subcontent" || slot < 0 || slot >= slotCount) return null;
		return {
			x0: boxes[4 * slot],
			y0: boxes[4 * slot + 1],
			x1: boxes[4 * slot + 2],
			y1: boxes[4 * slot + 3]
		};
	}
	/** The contents of a slot. An instance can have several, the cover first. */
	function imagesOf(slot) {
		const many = imageIds.get(slot);
		if (many) return many;
		const c = contentOf(slot);
		return c !== null ? [c] : [];
	}
	/** Remove rows, with their values: a row that comes back comes with them. The ids removed. */
	function removeRows(ids) {
		const removed = [];
		for (const id of ids) {
			const slot = slotMap.get(id);
			if (slot === void 0 || deletedMask[slot]) continue;
			deletedMask[slot] = 1;
			removed.push(id);
		}
		for (const propId of Object.keys(columnData).map(Number)) for (const id of removed) writeSlot(propId, slotMap.get(id), null);
		return removed;
	}
	async function requireFullColumn(propId) {
		if (fullColumnStatus[propId] === "loaded") return;
		if (_fullColumnPromise[propId]) return _fullColumnPromise[propId];
		fullColumnStatus[propId] = "loading";
		columnProgress[propId] = {
			counter: 0,
			max: 0,
			phase: "waiting",
			startedAt: performance.now()
		};
		const promise = (async () => {
			try {
				await whenReady();
				if (isView(propId)) await useContentColumnStore().requireFullColumn(propId);
				else if (derivedColumns[propId]) {
					await derivedColumns[propId].ready();
					fillDerived(propId);
				} else await _streamColumn(propId);
				if (_fullColumnPromise[propId] !== promise) return;
				fullColumnStatus[propId] = "loaded";
			} catch (e) {
				if (_fullColumnPromise[propId] === promise) dropColumn(propId);
				throw e;
			}
		})();
		_fullColumnPromise[propId] = promise;
		return promise;
	}
	function whenReady() {
		return waitFor(() => isReady.value);
	}
	/** Forget the values of a property: they are read again when asked for. */
	function dropColumn(propId) {
		delete columnData[propId];
		delete columnProgress[propId];
		delete _fullColumnPromise[propId];
		fullColumnStatus[propId] = "empty";
	}
	async function _streamColumn(propId) {
		ensureColumn(propId);
		if (!propertyApplies(rowKind, {
			id: propId,
			mode: _propModes[propId],
			systemKey: _propSystem[propId]
		})) return;
		const progress = columnProgress[propId];
		await apiStreamColumn(propId, (count) => {
			progress.max = count;
			progress.phase = "receiving";
			progress.receivedAt = performance.now();
		}, ({ ids, values }) => {
			progress.counter += ids.length;
			for (let i = 0; i < ids.length; i++) {
				const slot = slotMap.get(ids[i]);
				if (slot !== void 0) writeSlot(propId, slot, values[i]);
			}
		});
		progress.phase = "building";
		const col = columnData[propId];
		if (col?.kind === "tag") col.csr = buildCSR(col.sparse, slotCount);
	}
	/**
	* Write cells confirmed by the backend; null clears. A column nobody asked for is skipped: it
	* loads the right state when asked. Returns the ids of the rows written.
	*/
	async function applyValues(propId, ids, values) {
		if (isView(propId)) return [];
		await _fullColumnPromise[propId]?.catch(() => {});
		const loaded = fullColumnStatus[propId] === "loaded";
		const touched = [];
		for (let i = 0; i < ids.length; i++) {
			const slot = slotMap.get(ids[i]);
			if (slot === void 0) continue;
			if (loaded) writeSlot(propId, slot, values[i]);
			touched.push(ids[i]);
		}
		return touched;
	}
	/**
	* Scrub deleted tag ids out of every loaded tag column. Returns the instance ids whose value
	* changed, which is the dirty set the collections recompute from (dataStore._removeTags).
	*/
	function removeTagIds(tagIds) {
		if (!tagIds?.length) return [];
		const drop = new Set(tagIds);
		const touched = [];
		for (const propIdStr of Object.keys(columnData)) {
			const col = columnData[Number(propIdStr)];
			if (col?.kind !== "tag") continue;
			const slots = stripTagIds(col.sparse, slotCount, drop);
			if (!slots.length) continue;
			col.csr = void 0;
			for (const s of slots) touched.push(instanceIds[s]);
		}
		return touched;
	}
	/**
	* Instance ids whose value in a loaded tag column names any of `tagIds`. A column that is not loaded holds no value the filter / sort / group pipeline reads.
	*/
	function instancesWithTagIds(tagIds) {
		const want = new Set(tagIds);
		if (!want.size) return [];
		const ids = [];
		for (const propIdStr of Object.keys(columnData)) {
			const col = columnData[Number(propIdStr)];
			if (col?.kind !== "tag") continue;
			for (const s of slotsWithTagIds(col.sparse, slotCount, want)) ids.push(instanceIds[s]);
		}
		return ids;
	}
	/** The content each slot shows: the cover of an instance (-1: none), else the row itself. */
	function contentIds() {
		return rowKind === "instance" ? parents : instanceIds;
	}
	/** The content id of a slot, null when it has none. */
	function contentOf(slot) {
		const c = contentIds()[slot];
		return c > 0 ? c : null;
	}
	/** Subcontent rows: the id of the content a slot is a part of. */
	function parentOf(slot) {
		const c = parents[slot];
		return rowKind === "subcontent" && c > 0 ? c : null;
	}
	/** Instance and subcontent rows: the live slots whose parent (cover, content) it is. */
	function childrenOf(contentId) {
		if (!parentChains) parentChains = buildChains(parents, slotCount);
		return chainSlots(parentChains, contentId, deletedMask);
	}
	/** The live slots showing a content, or a part of it. */
	function slotsOfContent(contentId) {
		if (rowKind === "instance") return childrenOf(contentId);
		const s = slotMap.get(contentId);
		const own = s === void 0 || deletedMask[s] ? [] : [s];
		return rowKind === "content" ? own : [...own, ...childrenOf(contentId)];
	}
	/** The folders a slot is in: those of every file of its image. */
	function foldersOf(slot) {
		const c = parentOf(slot) ?? contentOf(slot);
		return c === null ? [] : fileTable.foldersOf(c);
	}
	/** Ids of the live rows showing a content. */
	function getInstancesByContent(contentId) {
		return slotsOfContent(contentId).map((s) => instanceIds[s]);
	}
	/** Ids of the live rows showing one of these contents. */
	function instancesOfContents(contents) {
		const ids = [];
		for (const c of contents) for (const s of slotsOfContent(c)) ids.push(instanceIds[s]);
		return ids;
	}
	function ensureNamespace(ns) {
		if (selectionMasks.has(ns)) return false;
		selectionMasks.set(ns, new Uint8Array(slotCount));
		selectionVersions[ns] = 0;
		return true;
	}
	function disposeNamespace(ns) {
		if (ns === "global") return;
		selectionMasks.delete(ns);
		delete selectionVersions[ns];
	}
	function selectionTick(ns = "global") {
		return selectionVersions[ns] ?? 0;
	}
	function bumpSelection(ns = "global") {
		selectionVersions[ns] = (selectionVersions[ns] ?? 0) + 1;
		onSelectionChange.emit(ns);
	}
	function isSelected(slot, ns = "global") {
		return selectionMasks.get(ns)?.[slot] === 1;
	}
	function isSelectedId(instanceId, ns = "global") {
		const slot = slotMap.get(instanceId);
		return slot !== void 0 && selectionMasks.get(ns)?.[slot] === 1;
	}
	function select(slots, ns = "global") {
		const mask = selectionMasks.get(ns);
		if (!mask) return;
		for (const s of slots) mask[s] = 1;
		bumpSelection(ns);
	}
	function deselect(slots, ns = "global") {
		const mask = selectionMasks.get(ns);
		if (!mask) return;
		for (const s of slots) mask[s] = 0;
		bumpSelection(ns);
	}
	function selectIds(instanceIds, ns = "global") {
		const mask = selectionMasks.get(ns);
		if (!mask) return;
		for (const id of instanceIds) {
			const s = slotMap.get(id);
			if (s !== void 0) mask[s] = 1;
		}
		bumpSelection(ns);
	}
	function deselectIds(instanceIds, ns = "global") {
		const mask = selectionMasks.get(ns);
		if (!mask) return;
		for (const id of instanceIds) {
			const s = slotMap.get(id);
			if (s !== void 0) mask[s] = 0;
		}
		bumpSelection(ns);
	}
	function clearSelection(ns = "global") {
		const mask = selectionMasks.get(ns);
		if (!mask) return;
		mask.fill(0);
		bumpSelection(ns);
	}
	function getSelectedIds(ns = "global") {
		const mask = selectionMasks.get(ns);
		if (!mask) return [];
		const ids = [];
		for (let s = 0; s < slotCount; s++) if (mask[s] === 1 && !deletedMask[s]) ids.push(instanceIds[s]);
		return ids;
	}
	function selectedCount(ns = "global") {
		const mask = selectionMasks.get(ns);
		if (!mask) return 0;
		let n = 0;
		for (let s = 0; s < slotCount; s++) if (mask[s] === 1 && !deletedMask[s]) n++;
		return n;
	}
	function clear() {
		slotMap.clear();
		slotCount = 0;
		slotEpoch++;
		deletedMask = new Uint8Array(0);
		selectionMasks.clear();
		selectionMasks.set("global", new Uint8Array(0));
		for (const k of Object.keys(selectionVersions)) delete selectionVersions[k];
		selectionVersions.global = 0;
		instanceIds = new Int32Array(0);
		hashes = [];
		parents = new Int32Array(0);
		boxes = new Float32Array(0);
		parentChains = null;
		parentIndex = new Int32Array(0);
		indexedRows = -1;
		imageIds.clear();
		imagesVersion.value++;
		for (const index of [
			columnData,
			_propTypes,
			_propModes,
			_propSystem,
			derivedColumns,
			fullColumnStatus,
			columnProgress,
			_fullColumnPromise
		]) for (const k of Object.keys(index)) delete index[Number(k)];
		baseProgress.loading = false;
		instanceCount.value = 0;
		isReady.value = false;
	}
	return {
		isReady,
		whenReady,
		instanceCount,
		slotMap,
		slotCount() {
			return slotCount;
		},
		slotEpoch() {
			return slotEpoch;
		},
		deletedMask() {
			return deletedMask;
		},
		selectionMask(ns = "global") {
			return selectionMasks.get(ns);
		},
		instanceIds() {
			return instanceIds;
		},
		contentIds,
		contentOf,
		parentOf,
		childrenOf,
		foldersOf,
		columnData,
		fullColumnStatus,
		columnProgress,
		baseProgress,
		onSelectionChange,
		selectionVersion,
		systemProps,
		load,
		setRows,
		removeRows,
		getRawBuffer,
		rawColumn,
		coverIndex,
		readSlot,
		slotsOfContent,
		instancesOfContents,
		getInstancesByContent,
		imagesOf,
		imagesVersion,
		boxOf,
		registerProperty,
		registerDerived,
		refreshDerived,
		requireFullColumn,
		dropColumn,
		applyValues,
		removeTagIds,
		instancesWithTagIds,
		isSelected,
		isSelectedId,
		select,
		deselect,
		selectIds,
		deselectIds,
		clearSelection,
		getSelectedIds,
		selectedCount,
		ensureNamespace,
		disposeNamespace,
		selectionTick,
		clear,
		rowKind
	};
}
function waitFor(test) {
	return new Promise((resolve) => {
		const look = () => test() ? resolve() : setTimeout(look, 30);
		look();
	});
}
var useColumnStore = defineStore("columnStore", () => createRowStore("instance"));
var useContentColumnStore = defineStore("contentColumnStore", () => createRowStore("content"));
var useSubcontentColumnStore = defineStore("subcontentColumnStore", () => createRowStore("subcontent"));
var ROW_KINDS = [
	"instance",
	"content",
	"subcontent"
];
/** The store holding the rows of a kind. */
function rowStore(kind) {
	if (kind === "content") return useContentColumnStore();
	if (kind === "subcontent") return useSubcontentColumnStore();
	return useColumnStore();
}
/** Read every row of the project: the contents first, the other rows are read through them. */
function loadAllRows() {
	const contents = rowStore("content").load();
	fileTable.clear();
	filesReady = contents.then(() => apiStreamRows("file", () => {}, (part) => {
		fileTable.set(part);
	}));
	return Promise.all([
		contents,
		rowStore("instance").load(contents),
		rowStore("subcontent").load(contents),
		filesReady
	]);
}
/** Resolves when the files are read. */
function whenFilesReady() {
	return filesReady;
}
function makeSource(kind) {
	return {
		kind,
		get rows() {
			return rowStore(kind);
		},
		parent: kind !== "content" ? {
			get source() {
				return rowSource("content");
			},
			index: () => rowStore(kind).coverIndex()
		} : null,
		applies: (prop) => !!prop && propertyApplies(kind, prop),
		async load() {
			const rows = rowStore(kind);
			await rows.whenReady();
			return { ids: rows.instanceIds().slice(0, rows.slotCount()) };
		}
	};
}
var sources = {
	instance: makeSource("instance"),
	content: makeSource("content"),
	subcontent: makeSource("subcontent")
};
function rowSource(kind) {
	return sources[kind ?? "instance"];
}
/**
* Carry a selection from one kind of rows to another through the parent index: instances → their
* covers, subcontents → their contents, contents → all their instances or subcontents; instance ↔
* subcontent through the contents. The target selection is replaced. Returns the number of rows
* selected on the target.
*/
function convertSelection(from, to, ns = "global") {
	if (from === to) return rowStore(to).selectedCount(ns);
	let n = 0;
	for (const step of selectionPath(from, to)) {
		const child = rowStore(step.from === "content" ? step.to : step.from);
		n = moveSelection(rowStore(step.from), rowStore(step.to), step.from !== "content", () => child.coverIndex(), (id) => child.childrenOf(id), ns);
	}
	return n;
}
//#endregion
//#region src/data/stores/instanceStore.ts
function emptyInstanceEntry(id) {
	return {
		id,
		contentId: null,
		imageUrl: "",
		properties: {},
		propertyStatus: {},
		selected: false
	};
}
/**
* The display entries of one kind of rows: the values the views show, read for the visible rows
* only. The column store holds what filters, sorts and groups need, and is never ahead of the
* backend; an edit shows here first (`pending`).
*/
function createEntryStore(rowKind) {
	const columnStore = rowStore(rowKind);
	const dataStore = useDataStore();
	const instanceData = /* @__PURE__ */ reactive({});
	const registrations = markRaw(/* @__PURE__ */ new Map());
	const registrationsChanged = /* @__PURE__ */ shallowRef(0);
	const registeredInstanceCount = computed(() => {
		registrationsChanged.value;
		const unique = /* @__PURE__ */ new Set();
		for (const { instanceIds } of registrations.values()) for (const id of instanceIds) unique.add(id);
		return unique.size;
	});
	const fetched = markRaw(/* @__PURE__ */ new Map());
	const inFlight = markRaw(/* @__PURE__ */ new Map());
	let epoch = 0;
	let batchTimer = null;
	function isAvailable(id, pid) {
		return !!fetched.get(id)?.has(pid) || !!inFlight.get(id)?.has(pid);
	}
	function addPair(map, id, pid) {
		let set = map.get(id);
		if (!set) {
			set = /* @__PURE__ */ new Set();
			map.set(id, set);
		}
		set.add(pid);
	}
	function delPair(map, id, pid) {
		const set = map.get(id);
		if (!set) return;
		set.delete(pid);
		if (set.size === 0) map.delete(id);
	}
	function createEntry(id) {
		const entry = emptyInstanceEntry(id);
		if (rowKind !== "instance") entry.rowKind = rowKind;
		placeEntry(entry);
		const slot = columnStore.slotMap.get(id);
		if (slot !== void 0) {
			entry.selected = columnStore.isSelected(slot);
			for (const prop of dataStore.propertyList) if (prop.systemKey && columnStore.fullColumnStatus[prop.id] === "loaded") entry[prop.systemKey] = columnStore.readSlot(prop.id, slot);
			entry.id = id;
		}
		instanceData[id] = entry;
		return instanceData[id];
	}
	function placeEntry(entry) {
		const slot = columnStore.slotMap.get(entry.id);
		const contentId = slot === void 0 ? null : columnStore.contentOf(slot);
		entry.contentId = contentId;
		entry.imageUrl = contentId === null ? "" : dataStore.baseImgUrl + contentId;
		if (rowKind === "subcontent" && slot !== void 0) {
			entry.parentId = columnStore.parentOf(slot);
			entry.box = columnStore.boxOf(slot);
		}
	}
	function writeValue(entry, pid, value, status) {
		if (value === void 0 || value === null) delete entry.properties[pid];
		else entry.properties[pid] = value;
		entry.propertyStatus[pid] = status;
		const key = dataStore.properties[pid]?.systemKey;
		if (key && key !== "id") entry[key] = value;
	}
	function sameIds(a, b) {
		if (a.length !== b.length) return false;
		for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) return false;
		return true;
	}
	/** Say which rows and properties a view shows: their values are read, all views together. */
	function register(key, instanceIds, propIds) {
		if (instanceIds.some((id) => id == null)) instanceIds = instanceIds.filter((id) => id != null);
		propIds = propIds.filter((id) => id != null);
		const previous = registrations.get(key);
		if (!previous || !sameIds(previous.instanceIds, instanceIds) || !sameIds(previous.propIds, propIds)) {
			registrations.set(key, {
				instanceIds: [...instanceIds],
				propIds: [...propIds]
			});
			registrationsChanged.value++;
			for (const id of instanceIds) if (!instanceData[id]) createEntry(id);
		}
		if (instanceIds.length && propIds.length) scheduleFetch();
	}
	function unregister(key) {
		registrations.delete(key);
		registrationsChanged.value++;
	}
	function scheduleFetch() {
		if (batchTimer !== null) return;
		batchTimer = setTimeout(fetchAll, 0);
	}
	async function fetchAll() {
		batchTimer = null;
		const groups = /* @__PURE__ */ new Map();
		for (const reg of registrations.values()) {
			if (reg.instanceIds.length === 0 || reg.propIds.length === 0) continue;
			const propIds = [...new Set(reg.propIds)].sort((a, b) => a - b);
			const sig = propIds.join(",");
			let group = groups.get(sig);
			if (!group) {
				group = {
					propIds,
					ids: /* @__PURE__ */ new Set()
				};
				groups.set(sig, group);
			}
			for (const id of reg.instanceIds) group.ids.add(id);
		}
		await Promise.all([...groups.values()].map((g) => ensureValues([...g.ids], g.propIds).catch((e) => {
			console.error("[instanceStore] values not read", e);
		})));
	}
	/** Read the values of rows that are not there yet. */
	async function ensureValues(ids, propIds) {
		const missing = ids.filter((id) => propIds.some((pid) => !isAvailable(id, pid)));
		if (missing.length === 0) return;
		const at = epoch, since = dataStore.lastSequence;
		for (const id of missing) for (const pid of propIds) addPair(inFlight, id, pid);
		try {
			await readValues(missing, propIds, () => at === epoch);
			if (at !== epoch) return;
			if (dataStore.lastSequence !== since) scheduleFetch();
			else for (const id of missing) for (const pid of propIds) addPair(fetched, id, pid);
		} finally {
			if (at === epoch) for (const id of missing) for (const pid of propIds) delPair(inFlight, id, pid);
		}
	}
	async function readValues(ids, propIds, alive) {
		const props = propIds.map((pid) => dataStore.properties[pid]).filter((p) => p && propertyApplies(rowKind, p));
		const own = props.filter((p) => !isField(p.id) && p.mode === (rowKind === "instance" ? PropertyMode.instance : PropertyMode.content));
		const ofCover = rowKind === "instance" ? props.filter((p) => !isField(p.id) && p.mode === PropertyMode.content) : [];
		const fields = props.filter((p) => isField(p.id));
		const rowsOfCover = /* @__PURE__ */ new Map();
		if (ofCover.length) for (const id of ids) {
			const slot = columnStore.slotMap.get(id);
			const cover = slot === void 0 ? null : columnStore.contentOf(slot);
			if (cover === null) continue;
			if (rowsOfCover.has(cover)) rowsOfCover.get(cover).push(id);
			else rowsOfCover.set(cover, [id]);
		}
		const [ownCells, coverCells] = await Promise.all([
			own.length ? apiGetValues(ids, own.map((p) => p.id)) : [],
			rowsOfCover.size ? apiGetValues([...rowsOfCover.keys()], ofCover.map((p) => p.id)) : [],
			...fields.map((p) => columnStore.requireFullColumn(p.id))
		]);
		if (!alive()) return;
		const cells = /* @__PURE__ */ new Map();
		for (const p of props) cells.set(p.id, /* @__PURE__ */ new Map());
		for (const part of ownCells) part.ids.forEach((id, i) => cells.get(part.propertyId).set(id, part.values[i]));
		for (const part of coverCells) part.ids.forEach((c, i) => rowsOfCover.get(c)?.forEach((id) => cells.get(part.propertyId).set(id, part.values[i])));
		for (const id of ids) {
			const slot = columnStore.slotMap.get(id);
			if (slot === void 0) continue;
			const entry = instanceData[id] ?? createEntry(id);
			for (const p of props) {
				if (entry.propertyStatus[p.id] === "pending") continue;
				const value = isField(p.id) ? columnStore.readSlot(p.id, slot) : cells.get(p.id).get(id);
				writeValue(entry, p.id, value instanceof Date ? value.toISOString() : cellFromServer(p.type, value), "confirmed");
			}
		}
	}
	/** Values confirmed by the backend, as it gives them. */
	function applyValues(propertyId, ids, values) {
		const type = dataStore.properties[propertyId]?.type;
		for (let i = 0; i < ids.length; i++) {
			const entry = instanceData[ids[i]];
			if (!entry || entry.propertyStatus[propertyId] === "pending") continue;
			writeValue(entry, propertyId, cellFromServer(type, values[i]), "confirmed");
		}
	}
	/** Rows whose image, files or tags changed: what they show, and read their values again. */
	function refreshRows(ids) {
		let any = false;
		for (const id of ids) {
			const entry = instanceData[id];
			if (!entry) continue;
			any = true;
			const slot = columnStore.slotMap.get(id);
			const deleted = slot === void 0 || columnStore.deletedMask()[slot] === 1;
			entry.id = id;
			placeEntry(entry);
			if (deleted) entry.id = deletedID;
			fetched.delete(id);
		}
		if (any) scheduleFetch();
	}
	/** Write a value locally, before or without its confirmation by the backend. */
	function setLocalValue(id, propertyId, value, status) {
		const entry = instanceData[id];
		if (entry) writeValue(entry, propertyId, value, status);
	}
	function clear() {
		epoch++;
		for (const k of Object.keys(instanceData)) delete instanceData[Number(k)];
		registrations.clear();
		fetched.clear();
		inFlight.clear();
		if (batchTimer !== null) {
			clearTimeout(batchTimer);
			batchTimer = null;
		}
		registrationsChanged.value++;
	}
	return {
		instanceData,
		registeredInstanceCount,
		register,
		unregister,
		ensureValues,
		applyValues,
		refreshRows,
		setLocalValue,
		clear,
		rowKind
	};
}
var useInstanceStore = defineStore("instanceStore", () => createEntryStore("instance"));
var useContentEntryStore = defineStore("contentEntryStore", () => createEntryStore("content"));
var useSubcontentEntryStore = defineStore("subcontentEntryStore", () => createEntryStore("subcontent"));
/** The entry store of a row kind. */
function entryStore(kind) {
	if (kind === "content") return useContentEntryStore();
	if (kind === "subcontent") return useSubcontentEntryStore();
	return useInstanceStore();
}
//#endregion
//#region src/utils/debugGroup.ts
/**
* Grouping diagnostics, for tracing a value edit from the data delta through to the group tree.
*
* Off in a production build, on in a dev build. Either way `window.__grpDebug` wins: set it to
* `true` in the console to turn the diagnostics on, or `false` to turn them off.
*
* The logs are costly to build, so a call whose argument walks slots or builds arrays belongs
* inside an `if (grpDebugOn())` block — `grpLog` returns early, but its argument is evaluated
* before the call.
*/
function grpDebugOn() {
	const flag = false;
	if (typeof flag === "boolean") return flag;
	return true;
}
function grpLog(tag, data) {
	if (!grpDebugOn()) return;
	if (data === void 0) console.log("%c[grp]%c " + tag, "color:#2E4FD0;font-weight:700", "");
	else console.log("%c[grp]%c " + tag, "color:#2E4FD0;font-weight:700", "", data);
}
function few(it, n = 20) {
	if (!it) return [];
	const out = [];
	for (const v of it) {
		out.push(v);
		if (out.length >= n) break;
	}
	return out;
}
var focus = [];
function grpSetFocus(ids) {
	focus = grpDebugOn() ? few(ids, 5) : [];
}
function grpFocus() {
	return focus;
}
//#endregion
//#region src/data/stores/dataStore.ts
/** least time between two runs of one counts refresh */
var COUNTS_MIN_GAP_MS = 1500;
var RETRY_MAX_MS = 1e4;
/**
* The data of the open project: its structure (properties, tags, folders...) and every change to
* it. The rows and their values are in the column stores (what is computed on) and the entry
* stores (what is shown).
*
* A write is always `commit`: the backend stores it, then `sync` brings every store up to date
* with what the backend has, the same way as for a change of another user.
*/
var useDataStore = defineStore("dataStore", () => {
	const columnStore = useColumnStore();
	const properties = /* @__PURE__ */ shallowRef({});
	const tags = /* @__PURE__ */ shallowRef({});
	const folders = /* @__PURE__ */ shallowRef({});
	const foldersRevision = /* @__PURE__ */ ref(0);
	const folderCounts = /* @__PURE__ */ shallowRef({});
	let folderCountsVersion = 0;
	const fileSources = /* @__PURE__ */ shallowRef({});
	const propertyGroups = /* @__PURE__ */ shallowRef({});
	const propertyOrder = /* @__PURE__ */ shallowRef(buildPropertyGroupOrder());
	const propertyTree = /* @__PURE__ */ ref([]);
	const history = /* @__PURE__ */ ref({
		undo: [],
		redo: []
	});
	let historyRequest = 0;
	const baseImgUrl = /* @__PURE__ */ shallowRef("");
	const dirty = {
		instance: /* @__PURE__ */ new Set(),
		content: /* @__PURE__ */ new Set(),
		subcontent: /* @__PURE__ */ new Set()
	};
	const isLoaded = /* @__PURE__ */ ref(false);
	const lastSequence = /* @__PURE__ */ ref(0);
	const onUndo = /* @__PURE__ */ ref(0);
	const historyChanged = /* @__PURE__ */ ref(0);
	const onChange = new EventEmitter();
	const onContentChange = new EventEmitter();
	const onSubcontentChange = new EventEmitter();
	const emitters = {
		instance: onChange,
		content: onContentChange,
		subcontent: onSubcontentChange
	};
	const levelCounts = /* @__PURE__ */ ref(null);
	const propertyList = computed(() => Object.values(properties.value).filter((f) => f.id != deletedID));
	const folderRoots = computed(() => Object.values(folders.value).filter((f) => f.parent == null));
	const tagList = computed(() => objValues$1(tags.value).filter((t) => t.id !== deletedID));
	const propertyGroupsList = computed(() => objValues$1(propertyGroups.value));
	const rootNodes = computed(() => {
		const result = [];
		for (const source of Object.values(fileSources.value)) {
			const childFolders = Object.values(folders.value).filter((f) => f.sourceId === source.id && f.parent == null);
			result.push({
				id: source.id,
				name: source.name || `Source ${source.id}`,
				type: "file_source",
				children: childFolders
			});
		}
		for (const folder of Object.values(folders.value)) if (folder.parent == null && folder.sourceId == null) result.push({
			id: folder.id,
			name: folder.name || `Folder ${folder.id}`,
			type: "folder",
			children: folder.children || []
		});
		return result;
	});
	function importFolders(list) {
		folders.value = buildFolderNodes(list.map((f) => ({ ...f })));
		folderCountsVersion++;
		foldersRevision.value++;
	}
	function importFileSources(list) {
		fileSources.value = Object.fromEntries(list.map((s) => [s.id, s]));
	}
	function living(index) {
		return Object.values(index).filter((x) => x.id !== deletedID);
	}
	function registerProperty(property) {
		properties.value[property.id] = property;
		for (const kind of ROW_KINDS) rowStore(kind).registerProperty(property);
	}
	function registerFields() {
		for (const field of FIELDS) registerProperty({ ...field });
		const contents = rowStore("content");
		const ofFile = (id, read) => {
			contents.registerDerived(id, {
				ready: whenFilesReady,
				build: () => {
					const ids = contents.instanceIds(), value = read();
					return (slot) => {
						const file = fileTable.firstOf(ids[slot]);
						return file ? value(file) : null;
					};
				}
			});
		};
		ofFile(FieldId.name, () => (f) => f.name);
		ofFile(FieldId.folder, () => (f) => f.folderId);
		ofFile(FieldId.createdAt, () => (f) => f.createdAt);
		ofFile(FieldId.path, () => {
			const prefixes = folderPathPrefixes(folders.value, fileSources.value);
			return (f) => prefixes.has(f.folderId) ? prefixes.get(f.folderId) + f.name : null;
		});
		columnStore.registerDerived(FieldId.imageCount, {
			ready: () => Promise.resolve(),
			build: () => (slot) => columnStore.imagesOf(slot).length
		});
	}
	/** Every property of the project. The deleted ones stay, marked, for what still names them. */
	async function importProperties(list) {
		const alive = new Set(list.map((p) => p.id));
		for (const old of living(properties.value)) {
			if (old.id < 0 || alive.has(old.id)) continue;
			for (const kind of ROW_KINDS) rowStore(kind).dropColumn(old.id);
			properties.value[old.id] = {
				...old,
				id: deletedID,
				name: deletedName
			};
		}
		const reloads = [];
		for (const property of list) {
			const old = properties.value[property.id];
			property.tags = old?.tags ?? (isTag(property.type) ? {} : void 0);
			const back = old?.id === deletedID;
			registerProperty(property);
			if (back) for (const kind of ROW_KINDS) reloads.push(rowStore(kind).requireFullColumn(property.id));
		}
		await Promise.all(reloads);
	}
	/**
	* Every tag of the project. The deleted ones stay, marked, so that a group or a badge still
	* naming one shows a label until it is computed again.
	*/
	function importTags(list) {
		const propertiesOfList = /* @__PURE__ */ new Map();
		for (const p of living(properties.value)) {
			if (p.tagListId == null) continue;
			if (propertiesOfList.has(p.tagListId)) propertiesOfList.get(p.tagListId).push(p);
			else propertiesOfList.set(p.tagListId, [p]);
		}
		const alive = new Set(list.map((t) => t.id));
		const removed = [];
		const moved = /* @__PURE__ */ new Set(), reparented = [];
		for (const old of living(tags.value)) {
			if (alive.has(old.id)) continue;
			removed.push(old.id);
			old.id = deletedID;
			old.value = deletedName;
		}
		for (const raw of list) {
			const owners = propertiesOfList.get(raw.listId);
			if (!owners) continue;
			const old = tags.value[raw.id];
			const tag = {
				id: raw.id,
				value: raw.value,
				parents: raw.parents,
				color: raw.color,
				propertyId: owners[0].id,
				count: old?.count ?? 0
			};
			if (old && old.id !== -999999999) {
				if (!sameIdSet(old.parents, tag.parents)) reparented.push(tag.id);
				else if (old.value !== tag.value) moved.add(tag.id);
			}
			tags.value[tag.id] = tag;
			for (const p of owners) (p.tags ??= {})[tag.id] = tag;
		}
		_rebuildTagTrees(living(properties.value).map((p) => p.id));
		for (const id of reparented) {
			moved.add(id);
			for (const c of tags.value[id]?.allChildren ?? []) moved.add(c);
		}
		for (const kind of ROW_KINDS) {
			const rows = rowStore(kind);
			const changed = rows.removeTagIds(removed);
			for (const id of changed) dirty[kind].add(id);
			for (const id of rows.instancesWithTagIds(moved)) dirty[kind].add(id);
			if (removed.length) entryStore(kind).refreshRows(Object.keys(entryStore(kind).instanceData).map(Number));
		}
	}
	function sameIdSet(a, b) {
		if (a.length !== b.length) return false;
		const s = new Set(a);
		return b.every((id) => s.has(id));
	}
	function _rebuildTagTrees(propIds) {
		for (const propId of propIds) {
			const propTags = properties.value[propId]?.tags;
			if (propTags) buildTagTree(propTags);
		}
		for (const tag of objValues$1(tags.value)) {
			tag.allChildren = getTagChildren(tag, tags.value);
			tag.allChildren.splice(tag.allChildren.indexOf(tag.id), 1);
			tag.allParents = getTagParents(tag, tags.value);
		}
	}
	/** Tell the views what changed. */
	function emitChanges() {
		for (const id of columnStore.instancesOfContents(dirty.content)) dirty.instance.add(id);
		if (grpDebugOn() && dirty.instance.size) grpLog("1 · dataStore emits dirty", {
			count: dirty.instance.size,
			instances: few(dirty.instance)
		});
		for (const kind of ROW_KINDS) {
			if (!dirty[kind].size) continue;
			const ids = dirty[kind];
			dirty[kind] = /* @__PURE__ */ new Set();
			emitters[kind].emit(ids);
		}
	}
	const SPARSE_DEAD_RATIO = .25;
	const SPARSE_DEAD_MIN = 1e4;
	let reloadRequested = false;
	function reloadPage(reason) {
		if (reloadRequested) return false;
		reloadRequested = true;
		console.warn(`[dataStore] ${reason}: reloading`);
		location.reload();
		return true;
	}
	function reloadIfSparse(ratio = SPARSE_DEAD_RATIO, minDead = SPARSE_DEAD_MIN) {
		if (!isLoaded.value || reloadRequested) return false;
		for (const kind of ROW_KINDS) {
			const store = rowStore(kind);
			const count = store.slotCount();
			if (!count) continue;
			const mask = store.deletedMask();
			let dead = 0;
			for (let s = 0; s < count; s++) if (mask[s]) dead++;
			if (dead >= minDead && dead / count >= ratio) return reloadPage("many deleted rows");
		}
		return false;
	}
	let syncing = null;
	let syncAgain = false;
	let baseRows = Promise.resolve();
	let epoch = 0;
	/** Bring the stores up to what the backend has. Resolves once a read started after the call is applied. */
	function sync() {
		if (syncing) {
			syncAgain = true;
			return syncing;
		}
		syncing = follow(epoch).finally(() => {
			syncing = null;
			if (syncAgain) return sync();
		});
		return syncing;
	}
	async function follow(at) {
		let retry = 0;
		do {
			syncAgain = false;
			try {
				await baseRows;
				if (at !== epoch) return;
				const delta = await apiGetDelta(lastSequence.value);
				if (at !== epoch) return;
				if (delta.reset === true) {
					reloadPage("too far behind the backend");
					return;
				}
				await applyDelta(delta);
				retry = 0;
			} catch (e) {
				if (at !== epoch) return;
				console.error("[dataStore] sync failed", e);
				retry = Math.min(retry ? retry * 2 : 1e3, RETRY_MAX_MS);
				await sleep(retry);
				if (at !== epoch) return;
				syncAgain = true;
			}
		} while (syncAgain);
	}
	async function applyDelta(delta) {
		const contents = rowStore("content"), zones = rowStore("subcontent");
		const goneContents = delta.deleted.content ?? [];
		for (const id of columnStore.removeRows(delta.deleted.instance ?? [])) dirty.instance.add(id);
		for (const id of zones.removeRows(goneContents)) dirty.subcontent.add(id);
		for (const id of contents.removeRows(goneContents)) dirty.content.add(id);
		const movedContents = fileTable.remove(delta.deleted.file ?? []);
		const { rows } = delta;
		for (const kind of [
			"content",
			"subcontent",
			"instance"
		]) {
			const part = rows[kind];
			if (!part?.ids.length) continue;
			rowStore(kind).setRows([part]);
			for (const id of part.ids) dirty[kind].add(id);
		}
		if (rows.file) for (const id of fileTable.set(rows.file)) movedContents.add(id);
		if (delta.fileSources) importFileSources(delta.fileSources);
		if (delta.folders) importFolders(delta.folders);
		if (delta.propertyGroups) propertyGroups.value = Object.fromEntries(delta.propertyGroups.map((g) => [g.id, g]));
		if (delta.properties) await importProperties(delta.properties);
		if (delta.tags) importTags(delta.tags);
		if (delta.folders || delta.fileSources) {
			contents.refreshDerived();
			for (const kind of ROW_KINDS) entryStore(kind).refreshRows(Object.keys(entryStore(kind).instanceData).map(Number));
		} else if (movedContents.size) contents.refreshDerived(movedContents);
		for (const id of movedContents) {
			if (contents.slotMap.has(id)) dirty.content.add(id);
			for (const s of zones.childrenOf(id)) dirty.subcontent.add(zones.instanceIds()[s]);
		}
		for (const kind of ROW_KINDS) entryStore(kind).refreshRows(dirty[kind]);
		entryStore("instance").refreshRows(columnStore.instancesOfContents(dirty.content));
		let tagged = false;
		for (const { propertyId, ids, values } of delta.values) {
			const prop = properties.value[propertyId];
			if (!prop || prop.id === -999999999) continue;
			tagged ||= isTag(prop.type);
			for (const kind of prop.mode === PropertyMode.instance ? ["instance"] : ["content", "subcontent"]) {
				for (const id of await rowStore(kind).applyValues(propertyId, ids, values)) dirty[kind].add(id);
				entryStore(kind).applyValues(propertyId, ids, values);
			}
			if (prop.mode === PropertyMode.content) ids.forEach((c, i) => {
				const covered = columnStore.getInstancesByContent(c);
				if (covered.length) entryStore("instance").applyValues(propertyId, covered, covered.map(() => values[i]));
			});
		}
		for (const ref of [
			properties,
			tags,
			folders,
			propertyGroups
		]) triggerRef(ref);
		if (delta.properties || delta.propertyGroups) buildPropertyTree();
		emitChanges();
		lastSequence.value = delta.sequence;
		const rowsChanged = !!(rows.instance || rows.content || rows.subcontent || delta.deleted.instance?.length || goneContents.length);
		if (rowsChanged) fetchLevelCounts();
		if (rowsChanged || rows.file || delta.deleted.file?.length || delta.folders || delta.fileSources) fetchFolderCounts();
		if (rowsChanged || tagged || delta.tags) fetchTagCounts();
	}
	const fetchLevelCounts = coalesced(async () => {
		try {
			levelCounts.value = await apiGetRowCounts();
		} catch {}
	}, COUNTS_MIN_GAP_MS);
	const countsLevel = /* @__PURE__ */ ref("content");
	function setCountsLevel(level) {
		if (countsLevel.value === level) return;
		countsLevel.value = level;
		if (isLoaded.value) fetchFolderCounts();
	}
	const fetchTagCounts = coalesced(async () => {
		try {
			const counts = await apiGetTagCounts();
			for (const tag of Object.values(tags.value)) tag.count = 0;
			for (const c of counts) if (tags.value[c.tagId]) tags.value[c.tagId].count += c.count;
			triggerRef(tags);
		} catch {}
	}, COUNTS_MIN_GAP_MS);
	const fetchFolderCounts = coalesced(async () => {
		if (!isLoaded.value) return;
		const level = countsLevel.value;
		const version = folderCountsVersion;
		const project = epoch;
		try {
			const counts = await apiGetFolderCounts(level);
			if (project !== epoch || !isLoaded.value || level !== countsLevel.value || version !== folderCountsVersion) return;
			folderCounts.value = counts;
		} catch {}
	}, COUNTS_MIN_GAP_MS);
	async function init() {
		baseImgUrl.value = `/projects/${usePanopticStore().connectionState?.connectedProject}/images/`;
		const progress = useProjectLoadStore();
		const state = await progress.track("data", () => apiGetState());
		registerFields();
		folderCountsVersion++;
		folderCounts.value = {};
		importFileSources(state.fileSources ?? []);
		importFolders(state.folders ?? []);
		propertyGroups.value = Object.fromEntries((state.propertyGroups ?? []).map((g) => [g.id, g]));
		await importProperties(state.properties ?? []);
		importTags(state.tags ?? []);
		lastSequence.value = state.sequence;
		baseRows = loadAllRows();
		baseRows.catch((e) => console.error("[dataStore] rows not read", e));
		fetchLevelCounts();
		const tabStore = useTabStore();
		await progress.track("tabs", () => tabStore.init());
		for (const ref of [
			properties,
			tags,
			folders,
			propertyGroups
		]) triggerRef(ref);
		await progress.track("tree", () => computePropertyTree());
		isLoaded.value = true;
		await progress.track("history", () => getHistory());
		sync();
		fetchTagCounts();
		fetchFolderCounts();
	}
	function clear() {
		epoch++;
		reloadRequested = false;
		baseRows = Promise.resolve();
		for (const kind of ROW_KINDS) {
			rowStore(kind).clear();
			entryStore(kind).clear();
			emitters[kind].clear();
			dirty[kind] = /* @__PURE__ */ new Set();
		}
		fileTable.clear();
		levelCounts.value = null;
		properties.value = {};
		tags.value = {};
		folders.value = {};
		foldersRevision.value++;
		folderCountsVersion++;
		folderCounts.value = {};
		fileSources.value = {};
		propertyGroups.value = {};
		propertyTree.value = [];
		propertyOrder.value = buildPropertyGroupOrder();
		history.value = {
			undo: [],
			redo: []
		};
		historyRequest++;
		isLoaded.value = false;
		lastSequence.value = 0;
		onUndo.value = 0;
	}
	/** The one write of the data. Once it resolves, the stores have the change. */
	async function commit(change) {
		const values = change.values?.map((v) => ({
			...v,
			values: v.values.map((x) => cellToServer(properties.value[v.propertyId]?.type ?? change.properties?.find((p) => p.id === v.propertyId)?.type, x))
		}));
		const res = await apiCommit({
			...change,
			values
		});
		await sync();
		if (!reloadIfSparse()) await getHistory();
		return res;
	}
	/**
	* Write cells of rows of one kind, in one change. The content properties of instances go to
	* their covers. The views show the values at once, `pending` until they are stored.
	*/
	async function setValues(kind, cells) {
		await optimistic(kind, cells, async () => {
			await commit({ values: cells.map((c) => onRows(kind, c)) });
		});
	}
	function onRows(kind, cells) {
		const prop = properties.value[cells.propertyId];
		if (!prop || isReadonly(prop)) throw new Error("This property cannot be written");
		if (prop.mode === PropertyMode.instance && kind !== "instance") throw new Error("These rows have no instance property");
		if (kind !== "instance" || prop.mode === PropertyMode.instance) return cells;
		const byCover = /* @__PURE__ */ new Map();
		cells.ids.forEach((id, i) => {
			const slot = columnStore.slotMap.get(id);
			const cover = slot === void 0 ? null : columnStore.contentOf(slot);
			if (cover !== null) byCover.set(cover, cells.values[i]);
		});
		return {
			propertyId: cells.propertyId,
			ids: [...byCover.keys()],
			values: [...byCover.values()]
		};
	}
	async function optimistic(kind, cells, write) {
		const shown = [];
		const show = (k, id, propertyId, value) => {
			const entry = entryStore(k).instanceData[id];
			if (!entry) return;
			shown.push({
				kind: k,
				id,
				propertyId,
				old: entry.properties[propertyId],
				value
			});
			entryStore(k).setLocalValue(id, propertyId, value, "pending");
		};
		for (const c of cells) {
			const { ids, values } = onRows(kind, c);
			const mode = properties.value[c.propertyId].mode;
			ids.forEach((id, i) => {
				if (mode === PropertyMode.instance) return show("instance", id, c.propertyId, values[i]);
				show("content", id, c.propertyId, values[i]);
				show("subcontent", id, c.propertyId, values[i]);
				for (const inst of columnStore.getInstancesByContent(id)) show("instance", inst, c.propertyId, values[i]);
			});
		}
		try {
			await write();
		} catch (e) {
			for (const s of shown.reverse()) entryStore(s.kind).setLocalValue(s.id, s.propertyId, s.old, "error");
			throw e;
		}
		for (const s of shown) {
			const entry = entryStore(s.kind).instanceData[s.id];
			if (entry && sameValue(entry.properties[s.propertyId], s.value)) {
				const type = properties.value[s.propertyId]?.type;
				entryStore(s.kind).setLocalValue(s.id, s.propertyId, cellFromServer(type, cellToServer(type, s.value)), "confirmed");
			}
		}
	}
	function sameValue(a, b) {
		return a == b || JSON.stringify(a) === JSON.stringify(b);
	}
	const kindOf = (rows) => rows[0]?.rowKind ?? "instance";
	/** Give the same value to rows of one kind. */
	async function setPropertyValue(propertyId, rows, value) {
		if (!Array.isArray(rows)) rows = [rows];
		if (!rows.length) return;
		const ids = [...new Set(rows.map((i) => i.id))];
		await setValues(kindOf(rows), [{
			propertyId,
			ids,
			values: ids.map(() => value)
		}]);
	}
	/** Add tags to what each row has. A `tag` property has one tag: it is replaced. */
	async function setTagPropertyValue(propertyId, rows, value) {
		if (!Array.isArray(rows)) rows = [rows];
		if (!rows.length || !value.length) return;
		const kind = kindOf(rows);
		const ids = [...new Set(rows.map((i) => i.id))];
		if (properties.value[propertyId].type === PropertyType.tag) return setPropertyValue(propertyId, rows, value.slice(-1));
		await commit({ addTags: [{
			propertyId,
			ids: onRows(kind, {
				propertyId,
				ids,
				values: ids
			}).ids,
			tags: value
		}] });
	}
	/** One instance per content. Returns the new instance ids. */
	async function createInstances(contentIds) {
		const res = await commit({ instances: contentIds.map((c, i) => ({
			id: -1 - i,
			contents: [c]
		})) });
		return Object.values(res.ids.instances ?? {});
	}
	async function addTag(propertyId, tagValue, parentIds, color = -1) {
		if (color === -1) color = Math.floor(Math.random() * 12);
		const res = await commit({ tags: [{
			id: -1,
			propertyId,
			value: tagValue,
			parents: parentIds ?? [],
			color
		}] });
		return tags.value[res.ids.tags[-1]];
	}
	async function addTagParent(tagId, parentId) {
		if (wouldCreateTagCycle(tags.value, tagId, parentId)) return;
		const { parents } = tags.value[tagId];
		if (parents.includes(parentId)) return;
		await commit({ tags: [{
			id: tagId,
			parents: [...parents, parentId]
		}] });
	}
	async function deleteTagParent(tagId, parentId) {
		await commit({ tags: [{
			id: tagId,
			parents: tags.value[tagId].parents.filter((p) => p !== parentId)
		}] });
	}
	async function deleteTag(tagId, dontAsk) {
		await commit({ delete: { tags: [tagId] } });
	}
	async function updateTag(tagId, value, color) {
		await commit({ tags: [{
			id: tagId,
			value,
			color
		}] });
	}
	/** The others become the first. */
	async function mergeTags(tagIds) {
		await commit({ mergeTags: tagIds });
	}
	async function addProperty(name, type, mode, group) {
		const res = await commit({ properties: [{
			id: -1,
			name,
			type,
			mode,
			propertyGroupId: group != null && group > 0 ? group : void 0
		}] });
		return properties.value[res.ids.properties[-1]];
	}
	async function updateProperty(propertyId, name, group) {
		await commit({ properties: [{
			id: propertyId,
			name,
			propertyGroupId: group === void 0 ? void 0 : group > 0 ? group : null
		}] });
		await useTabStore().getMainTab()?.update();
	}
	async function deleteProperty(propertyId) {
		await commit({ delete: { properties: [propertyId] } });
		const tab = useTabStore().getMainTab();
		if (tab) {
			tab.verifyState();
			await tab.update();
		}
	}
	async function addPropertyGroup(name) {
		await commit({ propertyGroups: [{
			id: -1,
			name
		}] });
	}
	async function updatePropertyGroup(id, name) {
		await commit({ propertyGroups: [{
			id,
			name
		}] });
	}
	async function deletePropertyGroup(id) {
		await commit({ delete: { property_groups: [id] } });
	}
	async function addFolder(path) {
		await apiStartAction("import.folder", { path });
	}
	async function importIiif(url) {
		await apiStartAction("import.iiif", { url });
	}
	async function resyncFileSource(sourceId) {
		await apiStartAction("import.resync", { source_id: sourceId });
	}
	async function deleteFolder(folderId) {
		await commit({ delete: { folders: [folderId] } });
	}
	async function deleteFileSource(sourceId) {
		await apiStartAction("source.delete", { source_id: sourceId });
	}
	async function undo() {
		if (!history.value.undo.length) return;
		await apiUndo();
		await afterHistoryMove();
	}
	async function redo() {
		if (!history.value.redo.length) return;
		await apiRedo();
		await afterHistoryMove();
	}
	async function afterHistoryMove() {
		await sync();
		await getHistory();
		onUndo.value++;
	}
	async function getHistory() {
		const request = ++historyRequest;
		const res = await apiGetHistory();
		if (request !== historyRequest) return;
		history.value = res;
		historyChanged.value++;
	}
	let savedOrder = buildPropertyGroupOrder();
	async function computePropertyTree() {
		savedOrder = (await apiGetUIData())[UIDataKeys.PROPERTY_ORDER] ?? buildPropertyGroupOrder();
		buildPropertyTree();
	}
	function mergeOrder(items, orderDict) {
		const result = {};
		const baseOrder = Number.MAX_SAFE_INTEGER / 2;
		for (const item of items) result[item.id] = orderDict.hasOwnProperty(item.id) ? orderDict[item.id] : baseOrder + item.id;
		return result;
	}
	function buildPropertyTree() {
		const props = objValues$1(properties.value).filter((p) => p.id !== deletedID);
		const groups = objValues$1(propertyGroups.value);
		const groupOrder = mergeOrder(groups, savedOrder.groups);
		const propsOrder = mergeOrder(props, savedOrder.properties);
		const tree = groups.map((g) => ({
			groupId: g.id,
			propertyIds: []
		}));
		tree.sort((a, b) => groupOrder[a.groupId] - groupOrder[b.groupId]);
		tree.push({
			groupId: PropertyGroupId.DEFAULT,
			propertyIds: []
		});
		tree.push({
			groupId: PropertyGroupId.METADATA,
			propertyIds: []
		});
		const groupToProperties = {};
		tree.forEach((n) => {
			groupToProperties[n.groupId] = [];
		});
		props.forEach((p) => {
			if (p.systemKey) p.propertyGroupId = PropertyGroupId.METADATA;
			if (p.propertyGroupId == void 0 || !groupToProperties[p.propertyGroupId]) p.propertyGroupId = PropertyGroupId.DEFAULT;
			if (groupToProperties[p.propertyGroupId]) groupToProperties[p.propertyGroupId].push(p.id);
		});
		tree.forEach((n) => {
			n.propertyIds = groupToProperties[n.groupId];
			n.propertyIds.sort((a, b) => propsOrder[a] - propsOrder[b]);
		});
		propertyTree.value = tree;
		flattenTreeOrder();
		triggerRef(propertyOrder);
	}
	function flattenTreeOrder() {
		const groupOrder = {};
		const propOrder = {};
		for (let i = 0; i < propertyTree.value.length; i++) {
			const val = propertyTree.value[i];
			if (val.groupId >= 0) groupOrder[val.groupId] = i;
		}
		let i = 0;
		for (const node of propertyTree.value) for (const prop of node.propertyIds) {
			i++;
			propOrder[prop] = i;
		}
		propertyOrder.value.properties = propOrder;
		propertyOrder.value.groups = groupOrder;
	}
	async function triggerPropertyTreeChange() {
		flattenTreeOrder();
		savedOrder = { ...propertyOrder.value };
		await apiSetUIData({ [UIDataKeys.PROPERTY_ORDER]: propertyOrder.value });
		triggerRef(properties);
	}
	/** The id of a built-in property (width, height...). */
	function getSysId(key) {
		for (const p of propertyList.value) if (p.systemKey === key) return p.id;
	}
	return {
		init,
		clear,
		isLoaded,
		lastSequence,
		sync,
		commit,
		countsLevel,
		setCountsLevel,
		levelCounts,
		folders,
		foldersRevision,
		folderCounts,
		fileSources,
		rootNodes,
		instances: useInstanceStore().instanceData,
		properties,
		tags,
		history,
		propertyGroups,
		propertyGroupsList,
		propertyTree,
		propertyOrder,
		folderRoots,
		tagList,
		propertyList,
		onChange,
		onContentChange,
		onSubcontentChange,
		get onSelectionChange() {
			return columnStore.onSelectionChange;
		},
		onUndo,
		historyChanged,
		getHistory,
		baseImgUrl,
		setValues,
		setPropertyValue,
		setTagPropertyValue,
		createInstances,
		addFolder,
		importIiif,
		deleteFolder,
		deleteFileSource,
		resyncFileSource,
		reloadIfSparse,
		addProperty,
		updateProperty,
		deleteProperty,
		addTag,
		addTagParent,
		deleteTagParent,
		updateTag,
		deleteTag,
		mergeTags,
		addPropertyGroup,
		updatePropertyGroup,
		deletePropertyGroup,
		undo,
		redo,
		triggerPropertyTreeChange,
		getSysId
	};
});
//#endregion
//#region test/sync/stubs/actionStore.ts
function useActionStore() {
	return { index: {} };
}
//#endregion
//#region src/core/SortManager.ts
/**
* SortManager — sorts instances by multiple properties.
*
* Operates on Int32Array of column-store slot indices.
* ImageOrder is keyed by slot (not instance ID).
*
* Column contract: sort() loads every sortBy column before computing.
* updateSelection() assumes those columns are already loaded.
*/
var LAST_STRING = "zzzzzzzzzzzzzzzzzzzzzzzzzzzz";
var SortDirection = /* @__PURE__ */ function(SortDirection) {
	SortDirection[SortDirection["Ascending"] = 1] = "Ascending";
	SortDirection[SortDirection["Descending"] = -1] = "Descending";
	return SortDirection;
}({});
function createSortState() {
	return /* @__PURE__ */ reactive({
		sortBy: [],
		options: {}
	});
}
function buildSortOption() {
	return { direction: 1 };
}
var sortParser = {
	[PropertyType.checkbox]: (x) => !x ? 0 : 1,
	[PropertyType.color]: (x) => isNaN(x) ? -1 : x,
	[PropertyType.date]: (x) => !x ? 0 : new Date(x).getTime(),
	[PropertyType.multi_tags]: (x) => !x ? 0 : x.length,
	[PropertyType.number]: (x) => x == void 0 ? Number.NEGATIVE_INFINITY : x,
	[PropertyType.path]: (x) => !x ? LAST_STRING : x.toLocaleLowerCase(),
	[PropertyType.string]: (x) => !x ? LAST_STRING : x.toLocaleLowerCase(),
	[PropertyType.tag]: (x) => !x ? LAST_STRING : x.toLocaleLowerCase(),
	[PropertyType.url]: (x) => !x ? LAST_STRING : x.toLocaleLowerCase(),
	[PropertyType._hash]: (x) => x,
	[PropertyType._folders]: (x, folders) => folders[x]?.name,
	[PropertyType._id]: (x) => x
};
function isNumericSortProp(p) {
	switch (p.type) {
		case PropertyType.checkbox:
		case PropertyType.color:
		case PropertyType.date:
		case PropertyType.multi_tags:
		case PropertyType.number:
		case PropertyType._id: return true;
		default: return false;
	}
}
function numericSortValue(slot, p, col, folders) {
	const raw = col.readSlot(p.id, slot);
	const parser = sortParser[p.type];
	const v = parser ? parser(raw, folders) : raw;
	if (v == null) return Number.NEGATIVE_INFINITY;
	const n = +v;
	return isNaN(n) ? Number.NEGATIVE_INFINITY : n;
}
function stringSortValue(slot, p, col, folders) {
	const raw = col.readSlot(p.id, slot);
	if (p.type === PropertyType.tag) {
		const tagLabel = Array.isArray(raw) && raw.length > 0 ? p.tags?.[raw[0]]?.value : void 0;
		return tagLabel ? tagLabel.toLocaleLowerCase() : LAST_STRING;
	}
	const parser = sortParser[p.type];
	const v = parser ? parser(raw, folders) : raw;
	return v != null ? String(v) : LAST_STRING;
}
function buildSortCols(col, slots, properties, maxSlot, folders) {
	return properties.map((p) => {
		if (isNumericSortProp(p)) {
			const arr = new Float64Array(maxSlot + 1);
			const { buf: raw, index } = col.rawColumn(p.id);
			if (raw instanceof Float64Array) {
				for (let i = 0; i < slots.length; i++) {
					const v = index ? raw[index[slots[i]]] ?? NaN : raw[slots[i]];
					arr[slots[i]] = isNaN(v) ? Number.NEGATIVE_INFINITY : v;
				}
				return arr;
			}
			for (let i = 0; i < slots.length; i++) arr[slots[i]] = numericSortValue(slots[i], p, col, folders);
			return arr;
		}
		const arr = new Array(maxSlot + 1).fill(LAST_STRING);
		for (let i = 0; i < slots.length; i++) arr[slots[i]] = stringSortValue(slots[i], p, col, folders);
		return arr;
	});
}
function updateSortCols(col, cols, slots, properties, maxSlot, folders) {
	for (let k = 0; k < properties.length; k++) {
		const p = properties[k];
		const arr = cols[k];
		if (arr instanceof Float64Array) {
			for (const s of slots) if (s <= maxSlot) arr[s] = numericSortValue(s, p, col, folders);
		} else for (const s of slots) if (s <= maxSlot) arr[s] = stringSortValue(s, p, col, folders);
	}
}
function compareSlotsByCols(slotA, slotB, cols, orders) {
	for (let k = 0; k < cols.length; k++) {
		const va = cols[k][slotA], vb = cols[k][slotB];
		if (va < vb) return -orders[k];
		if (va > vb) return orders[k];
	}
	return slotA - slotB;
}
function sortByPackedKey(slots, sortCols, orders) {
	const n = slots.length;
	if (n === 0) return slots;
	const colRanks = [];
	const numUniques = [];
	let keyScale = 1;
	for (let k = 0; k < sortCols.length; k++) {
		const col = sortCols[k];
		const ascending = orders[k] === 1;
		let vals;
		let unique;
		if (col instanceof Float64Array) {
			const v = new Float64Array(n);
			for (let i = 0; i < n; i++) v[i] = col[slots[i]];
			vals = v;
			unique = Float64Array.from(new Set(v));
			unique.sort();
		} else {
			const sc = col;
			const v = new Array(n);
			for (let i = 0; i < n; i++) v[i] = sc[slots[i]];
			vals = v;
			unique = Array.from(new Set(v)).sort();
		}
		const numUnique = unique.length;
		if (keyScale > Number.MAX_SAFE_INTEGER / numUnique / (n + 1)) return null;
		keyScale *= numUnique;
		const rankMap = /* @__PURE__ */ new Map();
		for (let j = 0; j < numUnique; j++) rankMap.set(unique[j], ascending ? j : numUnique - 1 - j);
		const ranks = new Uint32Array(n);
		for (let i = 0; i < n; i++) ranks[i] = rankMap.get(vals[i]) ?? 0;
		colRanks.push(ranks);
		numUniques.push(numUnique);
	}
	const packed = new Float64Array(n);
	let multiplier = 1;
	for (let k = colRanks.length - 1; k >= 0; k--) {
		const ranks = colRanks[k];
		for (let i = 0; i < n; i++) packed[i] += ranks[i] * multiplier;
		multiplier *= numUniques[k];
	}
	for (let i = 0; i < n; i++) packed[i] = packed[i] * n + i;
	packed.sort();
	const result = new Int32Array(n);
	for (let i = 0; i < n; i++) result[i] = slots[packed[i] % n];
	return result;
}
function binaryFindSlotIndex(sorted, slot, startIndex, cols, orders) {
	if (startIndex >= sorted.length) return sorted.length;
	let lo = startIndex, hi = sorted.length;
	let dist = hi - lo;
	while (dist > 10) {
		const center = lo + (dist >> 1);
		const cmp = compareSlotsByCols(slot, sorted[center], cols, orders);
		if (cmp === 0) return center;
		if (cmp < 0) hi = center + 1;
		else lo = center;
		dist = hi - lo;
	}
	for (let i = lo; i < hi; i++) if (compareSlotsByCols(slot, sorted[i], cols, orders) < 0) return i;
	return hi;
}
function mergeInsertSorted(old, insertSlots, removedSet, updatedSet, cols, orders) {
	const buf = new Int32Array(old.length + insertSlots.length);
	let resLen = 0, oldIdx = 0, nowIdx = 0;
	while (nowIdx < insertSlots.length) {
		const insertAt = binaryFindSlotIndex(old, insertSlots[nowIdx], oldIdx, cols, orders);
		for (let i = oldIdx; i < insertAt; i++) {
			const s = old[i];
			if (!updatedSet.has(s) && !removedSet.has(s)) buf[resLen++] = s;
			oldIdx++;
		}
		buf[resLen++] = insertSlots[nowIdx++];
	}
	for (let i = oldIdx; i < old.length; i++) {
		const s = old[i];
		if (!updatedSet.has(s) && !removedSet.has(s)) buf[resLen++] = s;
	}
	return buf.slice(0, resLen);
}
function buildScoreCol(col, slots, maxSlot, scores) {
	const ids = col.instanceIds();
	const missing = scores.maxIsBest ? Number.NEGATIVE_INFINITY : Number.POSITIVE_INFINITY;
	const arr = new Float64Array(maxSlot + 1).fill(missing);
	for (let i = 0; i < slots.length; i++) {
		const v = scores.valueIndex[ids[slots[i]]];
		if (v !== void 0 && !isNaN(v)) arr[slots[i]] = v;
	}
	return arr;
}
var SortManager = class {
	state;
	result;
	onResultChange;
	onStateChange;
	_sortCols = null;
	_sortColsMaxSlot = 0;
	scoreSource = () => void 0;
	withScores(slots, maxSlot, cols, orders) {
		const scores = this.scoreSource();
		if (!scores) return {
			cols,
			orders
		};
		return {
			cols: [buildScoreCol(this.col, slots, maxSlot, scores), ...cols],
			orders: [scores.maxIsBest ? -1 : 1, ...orders]
		};
	}
	rowKind = "instance";
	get col() {
		return rowStore(this.rowKind);
	}
	get sortBy() {
		const props = useDataStore().properties;
		return this.state.sortBy.filter((id) => propertyApplies(this.rowKind, props[id] ?? {}));
	}
	constructor(state) {
		this.onResultChange = new EventEmitter();
		this.onStateChange = new EventEmitter();
		if (state) this.state = state;
		else this.state = createSortState();
		this.result = { slots: new Int32Array(0) };
	}
	getRequiredColumns() {
		return [...this.sortBy];
	}
	async _ensureColumns() {
		const col = this.col;
		await Promise.all(this.getRequiredColumns().map((id) => col.requireFullColumn(id)));
	}
	clear() {
		this.result = { slots: new Int32Array(0) };
		this._sortCols = null;
	}
	async sort(slots, emit) {
		await this._ensureColumns();
		const data = useDataStore();
		const properties = this.sortBy.map((id) => data.properties[id]);
		const orders = this.sortBy.map((id) => this.state.options[id].direction === 1 ? 1 : -1);
		let maxSlot = 0;
		for (let i = 0; i < slots.length; i++) if (slots[i] > maxSlot) maxSlot = slots[i];
		this._sortCols = buildSortCols(this.col, slots, properties, maxSlot, data.folders);
		this._sortColsMaxSlot = maxSlot;
		const { cols, orders: ords } = this.withScores(slots, maxSlot, this._sortCols, orders);
		let sorted;
		if (cols.length === 0) sorted = slots.slice();
		else sorted = sortByPackedKey(slots, cols, ords) ?? (() => {
			const s = slots.slice();
			if (cols.length === 1) {
				const col0 = cols[0], ord0 = ords[0];
				s.sort((a, b) => {
					return (col0[a] < col0[b] ? -ord0 : col0[a] > col0[b] ? ord0 : 0) || a - b;
				});
			} else s.sort((a, b) => compareSlotsByCols(a, b, cols, ords));
			return s;
		})();
		this.result.slots = sorted;
		if (emit) this.onResultChange.emit(this.result);
		return this.result;
	}
	updateSelection(updated, removed) {
		const col = this.col;
		const data = useDataStore();
		const properties = this.sortBy.map((id) => data.properties[id]);
		const orders = this.sortBy.map((id) => this.state.options[id].direction === 1 ? 1 : -1);
		const updatedSlots = /* @__PURE__ */ new Set();
		for (const id of updated) {
			const s = col.slotMap.get(id);
			if (s !== void 0) updatedSlots.add(s);
		}
		const removedSlots = /* @__PURE__ */ new Set();
		for (const id of removed) {
			const s = col.slotMap.get(id);
			if (s !== void 0) removedSlots.add(s);
		}
		let needsRebuild = !this._sortCols;
		if (!needsRebuild) {
			for (const s of updatedSlots) if (s > this._sortColsMaxSlot) {
				needsRebuild = true;
				break;
			}
		}
		if (needsRebuild) {
			let maxSlot = this._sortColsMaxSlot;
			for (const s of updatedSlots) if (s > maxSlot) maxSlot = s;
			const allSlots = new Int32Array(this.result.slots.length + updatedSlots.size);
			let j = 0;
			for (let i = 0; i < this.result.slots.length; i++) allSlots[j++] = this.result.slots[i];
			for (const s of updatedSlots) allSlots[j++] = s;
			this._sortCols = buildSortCols(this.col, allSlots, properties, maxSlot, data.folders);
			this._sortColsMaxSlot = maxSlot;
		} else updateSortCols(this.col, this._sortCols, [...updatedSlots], properties, this._sortColsMaxSlot, data.folders);
		let maxSlot = this._sortColsMaxSlot;
		for (const s of updatedSlots) if (s > maxSlot) maxSlot = s;
		for (let i = 0; i < this.result.slots.length; i++) if (this.result.slots[i] > maxSlot) maxSlot = this.result.slots[i];
		const scoreSlots = [...this.result.slots, ...updatedSlots];
		const { cols, orders: ords } = this.withScores(scoreSlots, maxSlot, this._sortCols, orders);
		let insertArr = sortByPackedKey(Int32Array.from(updatedSlots), cols, ords);
		if (!insertArr) {
			insertArr = Int32Array.from(updatedSlots);
			insertArr.sort((a, b) => compareSlotsByCols(a, b, cols, ords));
		}
		const res = mergeInsertSorted(this.result.slots, insertArr, removedSlots, updatedSlots, cols, ords);
		this.result.slots = res;
		return this.result;
	}
	async update(emit) {
		await this.sort(this.result.slots);
		if (emit) this.onResultChange.emit(this.result);
	}
	setSort(propertyId, option) {
		if (option) this.state.options[propertyId] = option;
		else if (!this.state.options[propertyId]) this.state.options[propertyId] = buildSortOption();
		if (!this.state.sortBy.includes(propertyId)) this.state.sortBy.push(propertyId);
		this._sortCols = null;
		this.onStateChange.emit();
	}
	delSort(propertyId) {
		const index = this.state.sortBy.indexOf(propertyId);
		if (index < 0) return;
		this.state.sortBy.splice(index, 1);
		this._sortCols = null;
		this.onStateChange.emit();
	}
	verifyState(properties) {
		this.state.sortBy = this.state.sortBy.filter((id) => properties[id] && properties[id].id != -999999999);
		Object.keys(this.state.options).filter((id) => !properties[Number(id)] || properties[Number(id)].id == -999999999).forEach((id) => delete this.state.options[Number(id)]);
		this._sortCols = null;
	}
};
//#endregion
//#region src/core/group/types.ts
var GroupType = /* @__PURE__ */ function(GroupType) {
	GroupType["All"] = "all";
	GroupType["Selection"] = "selection";
	GroupType["Property"] = "property";
	GroupType["Cluster"] = "cluster";
	return GroupType;
}({});
var GroupSortType = /* @__PURE__ */ function(GroupSortType) {
	GroupSortType[GroupSortType["Size"] = 0] = "Size";
	GroupSortType[GroupSortType["Property"] = 1] = "Property";
	return GroupSortType;
}({});
//#endregion
//#region src/core/group/builders.ts
/**
* Group / GroupState / GroupOption factories.
*/
function buildGroup(id, slots, type = GroupType.All) {
	return {
		id,
		key: [],
		slots,
		type,
		children: [],
		depth: 0,
		order: -1,
		start: 0,
		end: 0,
		meta: { propertyValues: [] },
		view: { closed: false }
	};
}
function buildRoot(slots) {
	return buildGroup(0, slots);
}
function buildGroupOption(propertyId, properties) {
	const res = {
		direction: SortDirection.Ascending,
		type: GroupSortType.Property
	};
	if (properties[propertyId]?.type == PropertyType.date) res.stepUnit = DateUnit.Day;
	return res;
}
function createGroupState() {
	return {
		groupBy: [],
		options: {}
	};
}
/**
* Bring a saved state to the current shape, where a card level is the last groupBy level with
* `cards` set on its option:
* - `stacked: true` becomes a hash level drawn as cards. It is kept until the hash property's
*   id is known (the row stores are set up after the project's properties load).
* - `cards` (a card level held apart from groupBy) becomes that level.
* Returns true when the state changed.
*/
function normalizeGroupState(state, hashPropId) {
	let changed = false;
	const addCardLevel = (propertyId, option) => {
		const i = state.groupBy.indexOf(propertyId);
		if (i >= 0) state.groupBy.splice(i, 1);
		state.groupBy.push(propertyId);
		state.options[propertyId] = {
			...state.options[propertyId] ?? {},
			...option,
			cards: true
		};
	};
	if (state.cards !== void 0) {
		const cards = state.cards;
		if (cards) addCardLevel(cards.propertyId, {
			direction: cards.direction,
			type: cards.sort === "size" ? GroupSortType.Size : GroupSortType.Property
		});
		delete state.cards;
		changed = true;
	}
	if (state.stacked !== void 0) {
		if (state.stacked && hashPropId == null) return changed;
		if (state.stacked) addCardLevel(hashPropId, contentCardOption());
		delete state.stacked;
		changed = true;
	}
	return changed;
}
function contentCardOption() {
	return {
		direction: SortDirection.Ascending,
		type: GroupSortType.Property,
		cards: true
	};
}
//#endregion
//#region src/core/group/convertGroupResult.ts
/**
* The action context of rows of one kind: instances, contents or subcontents (the backend
* finds the contents of the others). `rowKind` stays in the front: it tells which store the result ids belong to.
*/
function levelContext(kind, ids, base = {}) {
	if (kind === "content") return {
		...base,
		rowKind: kind,
		instanceIds: [],
		contentIds: ids,
		subcontentIds: void 0
	};
	if (kind === "subcontent") return {
		...base,
		rowKind: kind,
		instanceIds: [],
		contentIds: void 0,
		subcontentIds: ids
	};
	return {
		...base,
		rowKind: "instance",
		instanceIds: ids,
		contentIds: void 0,
		subcontentIds: void 0
	};
}
//#endregion
//#region src/core/FilterManager.ts
var fullTextTypes = new Set([
	PropertyType.string,
	PropertyType.path,
	PropertyType.url
]);
function availableOperators(propertyType) {
	switch (propertyType) {
		case PropertyType.checkbox: return ["isTrue", "isFalse"];
		case PropertyType.color: return [
			"isSet",
			"notSet",
			"equal",
			"equalNot"
		];
		case PropertyType.date: return [
			"isSet",
			"notSet",
			"equal",
			"equalNot",
			"leq",
			"lower",
			"greater",
			"geq"
		];
		case PropertyType.image_link: return [
			"isSet",
			"notSet",
			"equal",
			"equalNot"
		];
		case PropertyType.multi_tags: return [
			"isSet",
			"notSet",
			"containsAll",
			"containsAny",
			"containsNot"
		];
		case PropertyType.number: return [
			"isSet",
			"notSet",
			"equal",
			"equalNot",
			"leq",
			"lower",
			"greater",
			"geq"
		];
		case PropertyType.path: return [
			"isSet",
			"notSet",
			"equal",
			"equalNot",
			"startsWith",
			"like",
			"notLike"
		];
		case PropertyType.string: return [
			"isSet",
			"notSet",
			"equal",
			"equalNot",
			"startsWith",
			"like",
			"notLike"
		];
		case PropertyType.tag: return [
			"isSet",
			"notSet",
			"containsAny",
			"containsNot"
		];
		case PropertyType.url: return [
			"isSet",
			"notSet",
			"equal",
			"equalNot",
			"like",
			"notLike",
			"startsWith"
		];
		case PropertyType._hash: return [
			"equal",
			"equalNot",
			"like",
			"notLike"
		];
		case PropertyType._id: return ["equal", "equalNot"];
		default: return [];
	}
}
var operatorMap = {
	["geq"]: (a, b) => b == void 0 ? true : a == void 0 ? false : a >= b,
	["leq"]: (a, b) => b == void 0 ? true : a == void 0 ? false : a <= b,
	["lower"]: (a, b) => b == void 0 ? true : a == void 0 ? false : a < b,
	["greater"]: (a, b) => b == void 0 ? true : a == void 0 ? false : a > b,
	["and"]: (a, b) => a && b,
	["or"]: (a, b) => a || b,
	["contains"]: (a, b) => isEmpty(b) ? true : isEmpty(a) ? false : a.includes(b),
	["equal"]: (a, b) => isEmpty(b) ? true : isEmpty(a) ? false : a == b,
	["equalNot"]: (a, b) => isEmpty(b) ? true : isEmpty(a) ? true : a != b,
	["isFalse"]: (a) => isEmpty(a) ? true : a == false,
	["isTrue"]: (a) => !!a,
	["isSet"]: (a) => !isEmpty(a),
	["notSet"]: (a) => isEmpty(a),
	["startsWith"]: (a, b) => isEmpty(b) ? true : isEmpty(a) ? false : a.startsWith(b),
	["like"]: (a, b) => isEmpty(b) ? true : isEmpty(a) ? false : !!a.match(b),
	["notLike"]: (a, b) => isEmpty(b) ? true : isEmpty(a) ? false : !a.match(b),
	["containsAll"]: (a, b) => {
		if (isEmpty(b)) return true;
		if (isEmpty(a)) return false;
		for (const tag of a) for (const tagSet of b) if (!tagSet.has(tag)) return false;
		return true;
	},
	["containsAny"]: (a, b) => {
		if (isEmpty(b)) return true;
		if (isEmpty(a)) return false;
		for (const tag of a) for (const tagSet of b) if (tagSet.has(tag)) return true;
		return false;
	},
	["containsNot"]: (a, b) => {
		if (isEmpty(b)) return true;
		if (isEmpty(a)) return true;
		for (const tag of a) for (const tagSet of b) if (tagSet.has(tag)) return false;
		return true;
	}
};
function createFilterGroup() {
	return {
		filters: [],
		groupOperator: "and",
		depth: 0,
		isGroup: true,
		id: -1
	};
}
function createFilterState() {
	return /* @__PURE__ */ reactive({
		folders: [],
		filter: createFilterGroup(),
		query: {
			type: "text",
			text: ""
		}
	});
}
function defaultOperator(propertyType) {
	switch (propertyType) {
		case PropertyType.checkbox: return "isTrue";
		case PropertyType.date: return "greater";
		default: return "isSet";
	}
}
function isEmpty(value) {
	return value === void 0 || value === "" || Array.isArray(value) && value.length === 0 || value === null;
}
function applyLeafFilterMaskAnd(col, filter, slots, mask, properties, tags, tagCache) {
	const property = properties[filter.propertyId];
	const operatorFunc = operatorMap[filter.operator];
	const n = slots.length;
	const propId = property.id;
	if (property.type !== PropertyType.string) {
		const { buf: raw, index } = col.rawColumn(propId);
		if (raw instanceof Float64Array) {
			const buf = new Float64Array(n);
			if (index) for (let i = 0; i < n; i++) buf[i] = raw[index[slots[i]]] ?? NaN;
			else for (let i = 0; i < n; i++) buf[i] = raw[slots[i]];
			const op = filter.operator;
			if (op === "isSet") {
				for (let i = 0; i < n; i++) if (mask[i] && isNaN(buf[i])) mask[i] = 0;
				return;
			}
			if (op === "notSet") {
				for (let i = 0; i < n; i++) if (mask[i] && !isNaN(buf[i])) mask[i] = 0;
				return;
			}
			if (filter.value == null) return;
			const b = property.type === PropertyType.date ? +new Date(filter.value) : Number(filter.value);
			if (isNaN(b)) return;
			if (op === "lower") {
				for (let i = 0; i < n; i++) if (mask[i] && (isNaN(buf[i]) || buf[i] >= b)) mask[i] = 0;
				return;
			}
			if (op === "leq") {
				for (let i = 0; i < n; i++) if (mask[i] && (isNaN(buf[i]) || buf[i] > b)) mask[i] = 0;
				return;
			}
			if (op === "greater") {
				for (let i = 0; i < n; i++) if (mask[i] && (isNaN(buf[i]) || buf[i] <= b)) mask[i] = 0;
				return;
			}
			if (op === "geq") {
				for (let i = 0; i < n; i++) if (mask[i] && (isNaN(buf[i]) || buf[i] < b)) mask[i] = 0;
				return;
			}
			if (op === "equal") {
				for (let i = 0; i < n; i++) if (mask[i] && buf[i] !== b) mask[i] = 0;
				return;
			}
			if (op === "equalNot") {
				for (let i = 0; i < n; i++) if (mask[i] && buf[i] === b) mask[i] = 0;
				return;
			}
		}
	}
	if (property.type === PropertyType.string) {
		const fvLower = filter.value ? filter.value.toLowerCase() : filter.value;
		for (let i = 0; i < n; i++) {
			if (!mask[i]) continue;
			const raw = col.readSlot(propId, slots[i]);
			if (!operatorFunc(raw ? raw.toLowerCase() : raw, fvLower)) mask[i] = 0;
		}
		return;
	}
	const filterValue = isTag(property.type) && filter.value ? tagCache.get(filter.id) ?? filter.value : filter.value;
	for (let i = 0; i < n; i++) {
		if (!mask[i]) continue;
		if (!operatorFunc(col.readSlot(propId, slots[i]), filterValue)) mask[i] = 0;
	}
}
function applyGroupFilterMask(col, group, slots, mask, properties, tags, tagCache) {
	const filters = group.filters.filter((f) => !isSkippedFilter(col.rowKind, f, properties));
	if (!filters.length) return;
	if (group.groupOperator === "and") {
		for (const f of filters) if (f.isGroup) applyGroupFilterMask(col, f, slots, mask, properties, tags, tagCache);
		else applyLeafFilterMaskAnd(col, f, slots, mask, properties, tags, tagCache);
		return;
	}
	const n = slots.length;
	const todoMask = new Uint8Array(mask);
	mask.fill(0);
	for (const f of filters) {
		let hasTodo = false;
		for (let i = 0; i < n; i++) if (todoMask[i]) {
			hasTodo = true;
			break;
		}
		if (!hasTodo) break;
		const workMask = new Uint8Array(todoMask);
		if (f.isGroup) applyGroupFilterMask(col, f, slots, workMask, properties, tags, tagCache);
		else applyLeafFilterMaskAnd(col, f, slots, workMask, properties, tags, tagCache);
		for (let i = 0; i < n; i++) if (workMask[i]) {
			mask[i] = 1;
			todoMask[i] = 0;
		}
	}
}
function extractFromMask(slots, mask) {
	let validCount = 0;
	for (let i = 0; i < mask.length; i++) if (mask[i]) validCount++;
	const valid = new Int32Array(validCount);
	const reject = new Int32Array(slots.length - validCount);
	let vi = 0, ri = 0;
	for (let i = 0; i < slots.length; i++) if (mask[i]) valid[vi++] = slots[i];
	else reject[ri++] = slots[i];
	return {
		valid,
		reject
	};
}
function filterByTextMask(col, slots, mask, queryText, textProps, tagProps, tags) {
	const query = queryText.toLocaleLowerCase();
	const n = slots.length;
	for (let i = 0; i < n; i++) {
		if (!mask[i]) continue;
		let found = false;
		for (const p of textProps) {
			const val = col.readSlot(p.id, slots[i]);
			if (val && val.toLocaleLowerCase().includes(query)) {
				found = true;
				break;
			}
		}
		if (!found) outer: for (const p of tagProps) {
			const value = col.readSlot(p.id, slots[i]);
			if (!value) continue;
			for (const tId of value) if (tags[tId]?.value.toLocaleLowerCase().includes(query)) {
				found = true;
				break outer;
			}
		}
		if (!found) mask[i] = 0;
	}
}
function filterByRegexMask(col, slots, mask, queryText, textProps, tagProps, tags) {
	let regex;
	try {
		regex = new RegExp(queryText, "i");
	} catch (e) {
		console.error("Invalid regex pattern:", e);
		return;
	}
	const n = slots.length;
	for (let i = 0; i < n; i++) {
		if (!mask[i]) continue;
		let found = false;
		for (const p of textProps) {
			const val = col.readSlot(p.id, slots[i]);
			if (val && regex.test(val)) {
				found = true;
				break;
			}
		}
		if (!found) outer: for (const p of tagProps) {
			const value = col.readSlot(p.id, slots[i]);
			if (!value) continue;
			for (const tId of value) if (tags[tId] && regex.test(tags[tId].value)) {
				found = true;
				break outer;
			}
		}
		if (!found) mask[i] = 0;
	}
}
async function filterByPluginMask(col, slots, mask, fnc, ctx) {
	const ids = col.instanceIds();
	const activeInstanceIds = [];
	for (let i = 0; i < slots.length; i++) if (mask[i]) activeInstanceIds.push(ids[slots[i]]);
	const { result } = await apiRunAction({
		function: fnc,
		context: levelContext(col.rowKind, activeInstanceIds, ctx)
	});
	const [group] = resultGroups(result);
	if (!group) return;
	const foundIds = new Set(group.ids);
	const foundContents = new Set(group.contentIds);
	const values = group.scores?.values;
	const contentScore = /* @__PURE__ */ new Map();
	const idScore = /* @__PURE__ */ new Map();
	if (values) {
		group.contentIds?.forEach((c, i) => contentScore.set(c, values[i]));
		group.ids?.forEach((id, i) => idScore.set(id, values[i]));
	}
	const valueIndex = {};
	for (let i = 0; i < slots.length; i++) {
		if (!mask[i]) continue;
		const id = ids[slots[i]];
		const c = [col.contentOf(slots[i]), col.parentOf(slots[i])].find((x) => x !== null && foundContents.has(x));
		if (c == null && !foundIds.has(id)) {
			mask[i] = 0;
			continue;
		}
		if (values) {
			const v = idScore.get(id) ?? contentScore.get(c);
			if (v !== void 0) valueIndex[id] = v;
		}
	}
	if (!group.scores) return;
	return {
		valueIndex,
		min: group.scores.min,
		max: group.scores.max,
		maxIsBest: group.scores.maxIsBest,
		description: group.scores.description
	};
}
function isPluginQuery(query) {
	return !!query?.text && query.type !== "text" && query.type !== "regex";
}
async function filterQueryMask(col, slots, mask, query, properties, tags) {
	if (!query?.text) return;
	const actions = useActionStore();
	const props = objValues(properties);
	const textProps = props.filter((p) => fullTextTypes.has(p.type));
	const tagProps = props.filter((p) => isTag(p.type));
	if (query.type === "text") {
		filterByTextMask(col, slots, mask, query.text, textProps, tagProps, tags);
		return;
	}
	if (query.type === "regex") {
		filterByRegexMask(col, slots, mask, query.text, textProps, tagProps, tags);
		return;
	}
	if (query.ctx && actions.index[query.type]) return await filterByPluginMask(col, slots, mask, query.type, query.ctx);
}
var FilterManager = class {
	ctx;
	state;
	result;
	lastFilterId;
	filterIndex;
	lastSlots;
	scores = void 0;
	queryStatus = /* @__PURE__ */ reactive({ running: 0 });
	onResultChange;
	onStateChange;
	rowKind = "instance";
	get col() {
		return rowStore(this.rowKind);
	}
	constructor(ctx, state) {
		this.ctx = ctx;
		this.lastFilterId = null;
		this.filterIndex = {};
		this.result = { slots: new Int32Array(0) };
		this.onResultChange = new EventEmitter();
		this.onStateChange = new EventEmitter();
		if (state) {
			this.state = state;
			this.recursiveRegister(this.state.filter);
		} else this.initFilterState();
		this.verifyState(ctx.properties, ctx.folders);
	}
	getRequiredColumns() {
		const ids = /* @__PURE__ */ new Set();
		const collect = (group) => {
			for (const f of group.filters) {
				if (isSkippedFilter(this.rowKind, f, this.ctx.properties)) continue;
				if (f.isGroup) collect(f);
				else ids.add(f.propertyId);
			}
		};
		collect(this.state.filter);
		return [...ids];
	}
	async _ensureColumns() {
		const col = this.col;
		const filterCols = this.getRequiredColumns();
		const query = this.state.query;
		let queryCols = [];
		if (query?.text && !isPluginQuery(query)) queryCols = objValues(this.ctx.properties).filter((p) => fullTextTypes.has(p.type) || isTag(p.type)).map((p) => p.id);
		const all = [...new Set([...filterCols, ...queryCols])];
		await Promise.all(all.map((id) => col.requireFullColumn(id)));
		if (this.state.folders.length > 0) await whenFilesReady();
	}
	load(state) {
		Object.assign(this.state, /* @__PURE__ */ toRefs(state));
		this.clear();
		this.filterIndex = {};
		this.recursiveRegister(this.state.filter);
	}
	clear() {
		this.result = { slots: new Int32Array(0) };
	}
	async filter(slots, emit) {
		this.lastSlots = slots;
		const res = await this.filterSlots(slots, true);
		this.result.slots = res.valid;
		if (emit) this.onResultChange.emit(this.result);
		return this.result;
	}
	async update(emit) {
		if (!this.lastSlots) return this.result;
		return this.filter(this.lastSlots, emit);
	}
	async updateSelection(instanceIds) {
		const col = this.col;
		const dirtySlots = /* @__PURE__ */ new Set();
		for (const id of instanceIds) {
			const slot = col.slotMap.get(id);
			if (slot !== void 0) dirtySlots.add(slot);
		}
		let keepCount = 0;
		for (let i = 0; i < this.result.slots.length; i++) if (!dirtySlots.has(this.result.slots[i])) keepCount++;
		const dirtySlotsArr = Int32Array.from(dirtySlots);
		const updated = await this.filterSlots(dirtySlotsArr);
		const newResult = new Int32Array(keepCount + updated.valid.length);
		let j = 0;
		for (let i = 0; i < this.result.slots.length; i++) if (!dirtySlots.has(this.result.slots[i])) newResult[j++] = this.result.slots[i];
		for (let i = 0; i < updated.valid.length; i++) newResult[j++] = updated.valid[i];
		this.result.slots = newResult;
		const ids = col.instanceIds();
		return {
			updated: new Set(Array.from(updated.valid, (s) => ids[s])),
			removed: new Set(Array.from(updated.reject, (s) => ids[s]))
		};
	}
	async filterSlots(slots, full = false) {
		const query = this.state.query;
		const searching = !!query?.text;
		if (searching) this.queryStatus.running++;
		let scores;
		const n = slots.length;
		const mask = new Uint8Array(n);
		mask.fill(1);
		try {
			await this._ensureColumns();
			scores = query?.text ? await filterQueryMask(this.col, slots, mask, query, this.ctx.properties, this.ctx.tags) : void 0;
		} finally {
			if (searching) this.queryStatus.running--;
		}
		const col = this.col;
		if (full || !this.scores) this.scores = scores;
		else if (scores) Object.assign(this.scores.valueIndex, scores.valueIndex);
		const deleted = col.deletedMask();
		for (let i = 0; i < n; i++) if (mask[i] && deleted[slots[i]]) mask[i] = 0;
		if (this.state.folders.length > 0) {
			const folderSet = new Set(this.state.folders);
			for (let i = 0; i < n; i++) if (mask[i] && !col.foldersOf(slots[i]).some((f) => folderSet.has(f))) mask[i] = 0;
		}
		const tagCache = this.buildTagCache();
		applyGroupFilterMask(col, this.state.filter, slots, mask, this.ctx.properties, this.ctx.tags, tagCache);
		return extractFromMask(slots, mask);
	}
	setFolders(folderIds) {
		this.state.folders = folderIds;
	}
	setQuery(query) {
		this.state.query = query;
	}
	addNewFilterGroup(parentId) {
		const group = createFilterGroup();
		const target = parentId != void 0 ? this.filterIndex[parentId] ?? this.state.filter : this.state.filter;
		target.filters.push(group);
		const reactive = target.filters[target.filters.length - 1];
		this.registerFilter(reactive);
		this.onStateChange.emit();
		return reactive;
	}
	addNewFilter(propertyId, parentId) {
		const filter = this.createFilter(propertyId);
		const target = parentId != void 0 ? this.filterIndex[parentId] ?? this.state.filter : this.state.filter;
		target.filters.push(filter);
		const reactive = target.filters[target.filters.length - 1];
		this.registerFilter(reactive);
		this.onStateChange.emit();
		return reactive;
	}
	deleteFilter(filterId) {
		Object.values(this.filterIndex).forEach((f) => {
			if (!f.isGroup) return;
			const g = f;
			g.filters = g.filters.filter((f) => f.id != filterId);
		});
		delete this.filterIndex[filterId];
		this.onStateChange.emit();
	}
	updateFilter(filterId, update) {
		if (this.filterIndex[filterId] == void 0 || this.filterIndex[filterId].isGroup) return;
		const filter = this.filterIndex[filterId];
		if (update.propertyId != void 0) this.changeFilter(filter, update.propertyId);
		const type = this.ctx.properties[filter.propertyId].type;
		if (update.operator != void 0 && availableOperators(type).includes(update.operator)) filter.operator = update.operator;
		if ("value" in update) filter.value = update.value ?? propertyDefault(type);
		this.onStateChange.emit();
	}
	updateFilterGroup(filterId, operator) {
		if (this.filterIndex[filterId] == void 0 || !this.filterIndex[filterId].isGroup) return;
		this.filterIndex[filterId].groupOperator = operator;
		this.onStateChange.emit();
	}
	verifyState(properties, folders) {
		const recursive = (group) => {
			const toRem = /* @__PURE__ */ new Set();
			group.filters.forEach((f) => {
				if (f.isGroup) recursive(f);
				else {
					const filter = f;
					if (!properties[filter.propertyId] || properties[filter.propertyId].id == -999999999) toRem.add(filter.id);
				}
			});
			group.filters = group.filters.filter((f) => !toRem.has(f.id));
		};
		recursive(this.state.filter);
		this.state.folders = this.state.folders.filter((fId) => folders[fId]);
	}
	buildTagCache() {
		const cache = /* @__PURE__ */ new Map();
		const visit = (group) => {
			for (const f of group.filters) {
				if (f.isGroup) {
					visit(f);
					continue;
				}
				const filter = f;
				const prop = this.ctx.properties[filter.propertyId];
				if (isTag(prop?.type) && Array.isArray(filter.value) && filter.value.length) cache.set(filter.id, filter.value.map((v) => new Set([...this.ctx.tags[v].allChildren, v])));
			}
		};
		visit(this.state.filter);
		return cache;
	}
	initFilterState() {
		this.state = createFilterState();
		this.registerFilter(this.state.filter);
	}
	changeFilter(filter, propertyId) {
		const newFilter = this.createFilter(propertyId);
		newFilter.id = filter.id;
		Object.assign(filter, newFilter);
	}
	registerFilter(filter) {
		if (filter.id >= 0) console.error("registerFilter should not receive a filter with valid id");
		filter.id = this.nextIndex();
		this.filterIndex[filter.id] = filter;
		return this.filterIndex[filter.id];
	}
	createFilter(propertyId) {
		const property = this.ctx.properties[propertyId];
		return {
			propertyId: property.id,
			operator: defaultOperator(property.type),
			value: propertyDefault(property.type),
			id: -1
		};
	}
	nextIndex() {
		const ids = Object.keys(this.filterIndex).map(Number);
		let index = ids.length ? Math.max(...ids) + 1 : 0;
		if (index === this.lastFilterId) index += 1;
		this.lastFilterId = index;
		return index;
	}
	recursiveRegister(filter) {
		if (filter.id < 0) filter = this.registerFilter(filter);
		else this.filterIndex[filter.id] = filter;
		if (!filter.isGroup) return;
		filter.filters.forEach((g) => this.recursiveRegister(g));
	}
};
//#endregion
//#region src/core/piles.ts
/**
* Build the pile layout for a leaf.
* `keyOf(slot)` gives the slot's key. A slot whose key is null gets its own pile: it cannot be
* known to share a value with anything. It is never dropped, so `order` stays a permutation of
* `slots` and the display order stays aligned with the group's membership.
* Returns undefined only for an empty leaf. A leaf where every key differs still gets a layout
* of single-slot piles, so every leaf of a card level renders through the same pile path.
*/
function computePiles(slots, keyOf, opts = {}) {
	if (slots.length === 0) return void 0;
	const bucketOf = /* @__PURE__ */ new Map();
	const piles = [];
	for (const s of slots) {
		const key = keyOf(s);
		if (key === null) {
			piles.push([s]);
			continue;
		}
		let bucket = bucketOf.get(key);
		if (!bucket) {
			bucket = [];
			bucketOf.set(key, bucket);
			piles.push(bucket);
		}
		bucket.push(s);
	}
	if (opts.sort === "size") {
		const dir = opts.direction ?? -1;
		piles.sort((a, b) => (a.length - b.length) * dir);
	}
	const order = new Array(slots.length);
	const bounds = new Array(piles.length + 1);
	let pos = 0;
	for (let k = 0; k < piles.length; k++) {
		bounds[k] = pos;
		for (const s of piles[k]) order[pos++] = s;
	}
	bounds[piles.length] = pos;
	return {
		order,
		bounds
	};
}
/** Piles of the rows showing the same image. A row with no image (`contentIds` ≤ 0) is alone. */
function computeContentPiles(slots, contentIds, opts) {
	return computePiles(slots, (s) => contentIds[s] > 0 ? contentIds[s] : null, opts);
}
/**
* The pile key of a property value. Empty values share one key, like the "none" group of a
* group-by. A list (tags) keys by its sorted members, so a card holds one exact set.
*/
function pileKey(value) {
	if (value === null || value === void 0 || typeof value === "number" && Number.isNaN(value)) return "\0";
	if (value instanceof Date) return "d" + value.getTime();
	if (Array.isArray(value)) return value.length === 0 ? "\0" : "l" + [...value].sort().join(",");
	return typeof value === "number" ? "n" + value : "s" + String(value);
}
/** Pile index that contains `slot`, or -1 if the slot is not in this pile layout. */
function pileIndexOfSlot(pile, slot) {
	const offset = pile.order.indexOf(slot);
	if (offset < 0) return -1;
	const { bounds } = pile;
	for (let k = 0; k < bounds.length - 1; k++) if (offset < bounds[k + 1]) return k;
	return bounds.length - 2;
}
//#endregion
//#region src/core/group/sort.ts
/**
* Group child-ordering helpers: sort a group's children by property value or by size,
* and assign DFS display order.
*/
function sortGroup(group, option) {
	const data = useDataStore();
	if (group.children.length == 0) return;
	if (option.type == GroupSortType.Property) sortGroupByProperty(group, option.direction, data.properties, data.folders);
	else sortGroupBySize(group, option.direction);
	for (let i = 0; i < group.children.length; i++) group.children[i].parentIdx = i;
}
function sortGroupByProperty(group, direction, properties, folders) {
	const sortable = {};
	for (const child of group.children) {
		const values = [];
		for (const propValue of child.meta.propertyValues) {
			const prop = properties[propValue.propertyId];
			const type = isTag(prop.type) ? PropertyType.tag : prop.type;
			let value = propValue.value;
			if (isTag(type) && value != void 0) {
				const tagObj = prop.tags?.[value];
				value = tagObj ? tagObj.value : String(value);
			}
			value = sortParser[type](value, folders);
			values.push(value);
		}
		sortable[child.id] = values;
	}
	group.children.sort((ca, cb) => {
		const a = sortable[ca.id];
		const b = sortable[cb.id];
		for (let i = 0; i < a.length; i++) {
			if (a[i] == b[i]) continue;
			if (a[i] < b[i]) return -1 * direction;
			return 1 * direction;
		}
		return 0;
	});
}
function sortGroupBySize(group, direction) {
	group.children.sort((a, b) => (a.slots.length - b.slots.length) * direction);
}
function setOrder(group) {
	let i = 0;
	const recursive = (g) => {
		g.order = i++;
		g.children.forEach((c) => recursive(c));
	};
	recursive(group);
}
//#endregion
//#region src/core/group/valueParser.ts
/**
* Per-PropertyType value normalizer used when bucketing slots into groups.
* Maps a raw column value to its group key (undefined/false for "no value").
*
* A numeric column stores "unset" as NaN in its raw buffer, but readSlot hands out null for the
* same slot. Both paths feed these parsers (the full rebuild reads the buffer directly, the
* incremental update goes through readSlot), so a numeric-backed parser must accept NaN, null and
* undefined and collapse all three to the same key — otherwise the two paths mint two different
* "no value" groups. undefined is that canonical key, as the tag, date and readSlot paths already
* produce it.
*
* Note isNaN(null) is false while isNaN(undefined) is true: use isNoValue, never bare isNaN.
*/
/**
* True for every spelling of "no value": null, undefined, the empty string and a NaN numeric
* slot. The single test shared by the parsers and by the views that ask whether a group is the
* empty bucket. 0 and false are values, not "no value".
*/
function isNoValue(x) {
	return x == void 0 || x === "" || typeof x === "number" && Number.isNaN(x);
}
var valueParser = {
	[PropertyType.checkbox]: (x) => {
		if (!x) return false;
		return true;
	},
	[PropertyType.color]: (x) => {
		if (isNoValue(x)) return void 0;
		return x;
	},
	[PropertyType.date]: (x) => {
		if (!x) return void 0;
		return x;
	},
	[PropertyType.number]: (x) => {
		if (isNoValue(x)) return void 0;
		return x;
	},
	[PropertyType.path]: (x) => {
		if (!x) return void 0;
		return x;
	},
	[PropertyType.string]: (x) => {
		if (!x) return void 0;
		return x;
	},
	[PropertyType.url]: (x) => {
		if (!x) return void 0;
		return x;
	},
	[PropertyType._hash]: (x) => x,
	[PropertyType._folders]: (x) => {
		if (isNoValue(x)) return void 0;
		return x;
	},
	[PropertyType._id]: (x) => {
		if (isNoValue(x)) return void 0;
		return x;
	},
	[PropertyType.tag]: (x) => {
		if (Array.isArray(x)) return x;
	},
	[PropertyType.multi_tags]: (x) => {
		if (Array.isArray(x)) return x;
	}
};
//#endregion
//#region src/core/group/dateBuckets.ts
/**
* Date bucket arithmetic — zero Date allocations in the group scan loop.
* Bucket key is a plain integer; the display Date range is computed once per unique key.
*/
function dateBucketKey(date, stepSize, unit) {
	if (!date) return void 0;
	if (!stepSize) stepSize = 1;
	if (!unit) unit = DateUnit.Day;
	if (unit === DateUnit.Year) return Math.floor(date.getUTCFullYear() / stepSize);
	if (unit === DateUnit.Month) {
		const totalMonths = date.getUTCFullYear() * 12 + date.getUTCMonth();
		return Math.floor(totalMonths / stepSize);
	}
	const stepMs = stepSize * DateUnitFactor[unit] * 1e3;
	return Math.floor(date.getTime() / stepMs);
}
function dateBucketRange(key, stepSize, unit) {
	if (!stepSize) stepSize = 1;
	if (unit === DateUnit.Year) {
		const year = key * stepSize;
		return {
			first: new Date(Date.UTC(year, 0, 1)),
			last: new Date(Date.UTC(year + stepSize, 0, 1))
		};
	}
	if (unit === DateUnit.Month) {
		const startMonth = key * stepSize;
		const endMonth = startMonth + stepSize;
		return {
			first: new Date(Date.UTC(Math.floor(startMonth / 12), startMonth % 12, 1)),
			last: new Date(Date.UTC(Math.floor(endMonth / 12), endMonth % 12, 1))
		};
	}
	const stepMs = stepSize * DateUnitFactor[unit] * 1e3;
	return {
		first: new Date(key * stepMs),
		last: /* @__PURE__ */ new Date(key * stepMs + stepMs - 1)
	};
}
//#endregion
//#region src/core/group/valueIndex.ts
/**
* GroupValueIndex — persistent value-key → stable-id map.
* Group IDs stay stable across rebuilds (so view state / collapse survives) because a
* given value-key always resolves to the same minted id. Nested Map keyed by each value
* in the key, with the id stored under the `null` leaf slot.
*/
var GroupValueIndex = class {
	index;
	idCounter;
	constructor() {
		this.index = /* @__PURE__ */ new Map();
		this.idCounter = 1;
	}
	get(valueKey) {
		let idx = this.index;
		for (const value of valueKey) {
			if (!idx.has(value)) idx.set(value, /* @__PURE__ */ new Map());
			idx = idx.get(value);
		}
		if (!idx.has(null)) idx.set(null, this.idCounter++);
		return idx.get(null);
	}
	delete(valueKey) {
		const path = [];
		let idx = this.index;
		for (const value of valueKey) {
			if (!idx.has(value)) return;
			path.push({
				map: idx,
				value
			});
			idx = idx.get(value);
		}
		idx.delete(null);
		for (let i = path.length - 1; i >= 0; i--) {
			const { map, value } = path[i];
			if (map.get(value).size > 0) break;
			map.delete(value);
		}
	}
};
//#endregion
//#region src/core/group/groupSlots.ts
function groupSlots(group) {
	if (!group.children.length) return group.slots;
	const res = [];
	const seen = /* @__PURE__ */ new Set();
	const walk = (g) => {
		if (!g.children.length) {
			for (const s of g.slots) if (!seen.has(s)) {
				seen.add(s);
				res.push(s);
			}
		} else g.children.forEach(walk);
	};
	walk(group);
	return res;
}
//#endregion
//#region src/core/group/GroupIterator.ts
var GroupIterator = class GroupIterator {
	isValid;
	group;
	manager;
	hostRev;
	groupId;
	options;
	constructor(manager, groupId, options) {
		this.isValid = true;
		this.manager = manager;
		this.hostRev = manager.rev;
		this.groupId = groupId ?? 0;
		this.options = options ?? {};
		this.group = this.getGroup();
		this.isValid = this.group !== void 0;
	}
	get isCurrent() {
		if (!this.isValid) return false;
		if (this.hostRev === this.manager.rev) return true;
		if (this.manager.index[this.groupId] !== this.group) return false;
		this.hostRev = this.manager.rev;
		return true;
	}
	clone(options) {
		return new GroupIterator(this.manager, this.groupId, options ?? this.options);
	}
	getGroup() {
		return this.manager.index[this.groupId];
	}
	at(groupId) {
		return new GroupIterator(this.manager, groupId, this.options);
	}
	nextGroup() {
		if (!this.isValid) return void 0;
		let current = this.group;
		if ((!current.view.closed || this.options.ignoreClosed) && current.children.length > 0) return this.at(current.children[0].id);
		let parent = current.parent;
		while (parent != void 0) {
			const next = parent.children[current.parentIdx + 1];
			if (next) return this.at(next.id);
			current = parent;
			parent = current.parent;
		}
	}
	prevGroup() {
		if (!this.isValid) return void 0;
		const current = this.group;
		const prevSibling = current.parent?.children[current.parentIdx - 1];
		if (prevSibling) if (prevSibling.children.length > 0 && (!prevSibling.view.closed || this.options.ignoreClosed)) {
			let lastChild = prevSibling.children[prevSibling.children.length - 1];
			while (lastChild.children.length > 0 && (!lastChild.view.closed || this.options.ignoreClosed)) lastChild = lastChild.children[lastChild.children.length - 1];
			return this.at(lastChild.id);
		} else return this.at(prevSibling.id);
		const parent = current.parent;
		if (parent && parent.parent) return this.at(parent.id);
	}
	isGroupBefore(it) {
		return this.group.order < it.group.order;
	}
	isGroupEqual(it) {
		return this.group.order == it.group.order;
	}
	isBefore(it) {
		return this.isGroupBefore(it);
	}
	rangeSlots() {
		return groupSlots(this.group);
	}
	advance() {
		return this.nextGroup();
	}
	collectRange(other) {
		const start = this.isBefore(other) ? this : other;
		const end = start === this ? other : this;
		const selected = [];
		let it = start;
		while (it) {
			if (!it.isValid) break;
			if (end.isBefore(it)) break;
			for (const s of it.rangeSlots()) selected.push(s);
			it = it.advance();
		}
		return selected;
	}
};
var ImageIterator = class ImageIterator extends GroupIterator {
	slot;
	slots;
	imageIdx;
	/** Level of the slot: the rows of the tree the iterator walks. */
	get rowKind() {
		return this.manager.rowKind ?? "instance";
	}
	constructor(manager, groupId, imageIdx, options) {
		super(manager, groupId, options);
		this.imageIdx = imageIdx ?? 0;
		if (this.isValid && this.shouldSkipGroup(this.group)) {
			const next = this.nextGroup();
			if (next) {
				this.groupId = next.groupId;
				Object.defineProperty(this, "group", {
					value: next.group,
					writable: false
				});
				this.imageIdx = 0;
			} else this.isValid = false;
		}
		if (this.isValid) {
			this.slots = this.getSlots();
			this.slot = this.slots[0];
		}
	}
	pile() {
		return this.manager.pileIndex.get(this.groupId);
	}
	shouldSkipGroup(group) {
		return group.children.length > 0;
	}
	positionCount(group) {
		const pile = this.manager.pileIndex.get(group.id);
		return pile ? pile.bounds.length - 1 : group.slots.length;
	}
	get isCurrent() {
		if (!this.isValid) return false;
		if (this.hostRev === this.manager.rev) return true;
		if (this.manager.index[this.groupId] !== this.group) return false;
		if (this.group.children.length) return false;
		if (this.imageIdx >= this.positionCount(this.group)) return false;
		const now = this.getSlots();
		if (now.length !== this.slots.length) return false;
		for (let i = 0; i < now.length; i++) if (now[i] !== this.slots[i]) return false;
		this.hostRev = this.manager.rev;
		return true;
	}
	static fromGroupIterator(it, options) {
		if (!it?.isValid) return void 0;
		const imageIt = new ImageIterator(it["manager"], it.group.id, 0, options);
		if (!imageIt.isValid) return void 0;
		return imageIt;
	}
	getSlots() {
		const pile = this.pile();
		if (pile) {
			const k = this.imageIdx;
			return pile.order.slice(pile.bounds[k], pile.bounds[k + 1]);
		}
		return [this.group.slots[this.imageIdx]];
	}
	nextGroup() {
		let next = super.nextGroup();
		while (next) {
			if (!next.isValid) return void 0;
			const group = next.group;
			if ((!group.view.closed || this.options.ignoreClosed) && !this.shouldSkipGroup(group)) {
				const lastIndex = this.positionCount(group) - 1;
				return new ImageIterator(this.manager, next.group.id, lastIndex, this.options);
			}
			next = next.nextGroup();
		}
	}
	prevGroup() {
		let prev = super.prevGroup();
		while (prev) {
			if (!prev.isValid) return void 0;
			const group = prev.group;
			if ((!group.view.closed || this.options.ignoreClosed) && !this.shouldSkipGroup(group)) return new ImageIterator(this.manager, prev.group.id, 0, this.options);
			prev = prev.prevGroup();
		}
	}
	nextImages() {
		if (!this.isValid) return void 0;
		let current = this;
		let nextIdx = current.imageIdx + 1;
		while (current) {
			if (nextIdx < this.positionCount(current.group)) return new ImageIterator(this.manager, current.groupId, nextIdx, this.options);
			current = current.nextGroup();
			nextIdx = 0;
		}
	}
	prevImages() {
		if (!this.isValid) return void 0;
		let current = this;
		let prevIdx = current.imageIdx - 1;
		while (current) {
			if (prevIdx >= 0) return new ImageIterator(this.manager, current.groupId, prevIdx, this.options);
			current = current.prevGroup();
			if (current) prevIdx = this.positionCount(current.group) - 1;
		}
	}
	isBefore(it) {
		return this.isImageBefore(it);
	}
	rangeSlots() {
		return this.slots;
	}
	advance() {
		return this.nextImages();
	}
	isImageBefore(it) {
		if (this.isGroupEqual(it)) return this.imageIdx < it.imageIdx;
		return this.isGroupBefore(it);
	}
	isImageEqual(it) {
		return this.isGroupEqual(it) && this.imageIdx == it.imageIdx;
	}
	clone(options) {
		return new ImageIterator(this.manager, this.groupId, this.imageIdx, options ?? this.options);
	}
	getImageOrder() {
		this.manager.ensureOrderedIds();
		const group = this.manager.index[this.groupId];
		if (!group) return 0;
		const pile = this.manager.pileIndex.get(this.groupId);
		if (pile) return group.start + pile.bounds[this.imageIdx];
		return group.start + this.imageIdx;
	}
};
//#endregion
//#region src/core/group/GroupResult.ts
/**
* GroupResult
* The composed result of a group() build: the tree data (index / imageToGroups /
* orderedIds / valueIndex / pileIndex), the reactive result-change signal, and the
* navigators (iterators) over the display order.
*
* Extracted out of GroupManager so the engine (slots + groupBy → tree) stays separate
* from the *result* object views read and iterate. GroupResult is the IteratorHost —
* iterators are constructed from it, not from the manager (see collection_inspection_mission.md).
*/
var GroupResult = class {
	rowKind = "instance";
	get col() {
		return rowStore(this.rowKind);
	}
	root;
	index;
	imageToGroups;
	valueIndex;
	cacheStale;
	pileIndex;
	_orderedIds;
	get orderedIds() {
		this.ensureOrderedIds();
		return this._orderedIds;
	}
	version;
	onResultChange;
	rev;
	constructor() {
		this.root = void 0;
		this.index = {};
		this.imageToGroups = /* @__PURE__ */ new Map();
		this.valueIndex = new GroupValueIndex();
		this._orderedIds = new Int32Array(0);
		this.cacheStale = false;
		this.pileIndex = /* @__PURE__ */ new Map();
		this.version = /* @__PURE__ */ ref(0);
		this.onResultChange = new EventEmitter();
		this.rev = 0;
	}
	clear() {
		this.root = void 0;
		this.index = {};
		this.imageToGroups = /* @__PURE__ */ new Map();
		this.valueIndex = new GroupValueIndex();
		this._orderedIds = new Int32Array(0);
		this.cacheStale = false;
		this.pileIndex = /* @__PURE__ */ new Map();
		this.rev++;
	}
	emitResult() {
		this.version.value++;
		this.onResultChange.emit(this);
	}
	getGroupIterator(groupId, options) {
		return new GroupIterator(this, groupId, options);
	}
	getImageIterator(groupId, imageIdx, options) {
		return new ImageIterator(this, groupId, imageIdx, options);
	}
	findImageIterator(groupId, imageId) {
		const group = this.index[groupId];
		if (!group) return void 0;
		const targetSlot = this.col.slotMap.get(imageId);
		if (targetSlot === void 0) return void 0;
		const pile = this.pileIndex.get(groupId);
		const idx = pile ? pileIndexOfSlot(pile, targetSlot) : group.slots.indexOf(targetSlot);
		if (idx < 0) return void 0;
		return this.getImageIterator(groupId, idx);
	}
	buildOrdinalRanges() {
		this.cacheStale = true;
		this.rev++;
	}
	ensureOrderedIds() {
		if (!this.cacheStale) return;
		this.cacheStale = false;
		if (!this.root) {
			this._orderedIds = new Int32Array(0);
			return;
		}
		const ids = this.col.instanceIds();
		let total = 0;
		const count = (group) => {
			if (group.children.length === 0) {
				const pile = this.pileIndex.get(group.id);
				total += pile ? pile.order.length : group.slots.length;
			} else for (const child of group.children) count(child);
		};
		count(this.root);
		const orderedIds = new Int32Array(total);
		let pos = 0;
		const dfs = (group) => {
			group.start = pos;
			if (group.children.length === 0) {
				const pile = this.pileIndex.get(group.id);
				const slots = pile ? pile.order : group.slots;
				for (const s of slots) orderedIds[pos++] = ids[s];
			} else for (const child of group.children) dfs(child);
			group.end = pos;
		};
		dfs(this.root);
		this._orderedIds = orderedIds;
	}
};
//#endregion
//#region src/core/group/GroupNavigator.ts
var GroupNavigator = class {
	result;
	selectionNamespace = "global";
	lastImage;
	lastGroup;
	constructor(result) {
		this.result = result;
		this.lastImage = void 0;
		this.lastGroup = void 0;
	}
	toggleGroup(groupId, emit) {
		const group = this.result.index[groupId];
		if (!group) return;
		group.view.closed = !group.view.closed;
		if (emit) this.result.emitResult();
	}
	openGroup(groupId, emit) {
		const group = this.result.index[groupId];
		if (!group) return;
		group.view.closed = false;
		if (emit) this.result.emitResult();
	}
	closeGroup(groupId, emit) {
		const group = this.result.index[groupId];
		if (!group) return;
		group.view.closed = true;
		if (emit) this.result.emitResult();
	}
	setSelectionNamespace(ns) {
		this.selectionNamespace = ns;
		this.result.col.ensureNamespace(ns);
	}
	clearSelection() {
		this.result.col.clearSelection(this.selectionNamespace);
		this.clearLastSelected();
	}
	clearLastSelected() {
		this.lastGroup = void 0;
		this.lastImage = void 0;
	}
	selectImageIterator(iterator, shift = false) {
		if (!iterator?.isValid) return;
		if (shift) this._shiftSelect(iterator);
		this.result.col.select(iterator.slots, this.selectionNamespace);
		this.clearLastSelected();
		this.lastImage = iterator.clone();
	}
	unselectImageIterator(iterator) {
		if (!iterator?.isValid) return;
		this.result.col.deselect(iterator.slots, this.selectionNamespace);
		this.clearLastSelected();
	}
	toggleImageIterator(iterator, shift = false) {
		if (!iterator?.isValid) return;
		const col = this.result.col;
		if (iterator.slots.every((s) => col.isSelected(s, this.selectionNamespace))) this.unselectImageIterator(iterator);
		else this.selectImageIterator(iterator, shift);
	}
	toggleAll() {
		const iterator = this.result.getGroupIterator();
		this.toggleGroupIterator(iterator);
	}
	_shiftSelect(iterator) {
		if (!this.lastImage?.isCurrent) return false;
		const selected = this.lastImage.collectRange(iterator);
		if (selected.length) {
			this.result.col.select(selected, this.selectionNamespace);
			return true;
		}
		return false;
	}
	_shiftGroup(iterator) {
		if (!this.lastGroup?.isCurrent) return false;
		const selected = this.lastGroup.collectRange(iterator);
		if (selected.length) {
			this.result.col.select(selected, this.selectionNamespace);
			return true;
		}
		return false;
	}
	unselectImage(imageId) {
		this.result.col.deselectIds([imageId], this.selectionNamespace);
	}
	selectImage(imageId) {
		this.result.col.selectIds([imageId], this.selectionNamespace);
	}
	selectImages(imageIds) {
		this.result.col.selectIds(imageIds, this.selectionNamespace);
	}
	unselectImages(imageIds) {
		this.result.col.deselectIds(imageIds, this.selectionNamespace);
	}
	isGroupSelected(group) {
		const col = this.result.col;
		col.selectionTick(this.selectionNamespace);
		const slots = group ? groupSlots(group) : void 0;
		if (!slots?.length) return false;
		return !slots.some((s) => !col.isSelected(s, this.selectionNamespace));
	}
	selectGroup(group) {
		this.result.col.select(groupSlots(group), this.selectionNamespace);
	}
	unselectGroup(group) {
		this.result.col.deselect(groupSlots(group), this.selectionNamespace);
	}
	selectGroupIterator(iterator, shift = false) {
		if (!iterator?.isValid) return;
		if (shift) this._shiftGroup(iterator);
		this.selectGroup(iterator.group);
		this.clearLastSelected();
		this.lastGroup = iterator.clone();
	}
	unselectGroupIterator(iterator) {
		if (!iterator?.isValid) return;
		this.unselectGroup(iterator.group);
		this.clearLastSelected();
	}
	toggleGroupIterator(iterator, shift = false) {
		if (!iterator?.isValid) return;
		if (this.isGroupSelected(iterator.group)) this.unselectGroupIterator(iterator);
		else this.selectGroupIterator(iterator, shift);
	}
};
//#endregion
//#region src/core/group/groupOps.ts
function refreshSubGroupType(parent) {
	if (!parent.children.length) {
		parent.subGroupType = void 0;
		return;
	}
	const t = parent.children[0].type;
	parent.subGroupType = parent.children.every((c) => c.type === t) ? t : void 0;
}
function finalise(host, emit, touched) {
	host.applyPiles(touched);
	setOrder(host.result.root);
	host.buildOrdinalRanges();
	if (emit) host.emitResult();
}
function slotsOf(col, instanceIds) {
	const slots = [];
	for (const id of instanceIds) {
		const s = col.slotMap.get(id);
		if (s !== void 0) slots.push(s);
	}
	return slots;
}
function addCustomGroups(host, targetGroupId, groups, emit) {
	const c = applyClusterGroups(host, targetGroupId, groups);
	if (!c) return;
	finalise(host, emit, host.overlay.containerGroups(c));
}
function applyClusterGroups(host, targetGroupId, groups) {
	if (!host.result.index[targetGroupId] || !groups.length) return void 0;
	const overlay = host.overlay;
	const node = overlay.nodeOf(targetGroupId);
	const c = node ? node.c : overlay.ensureContainer(targetGroupId);
	const up = node ? node.idx : 0;
	overlay.killChildren(c, up);
	for (const group of groups) {
		const slots = group.slots;
		group.slots = [];
		group.type = GroupType.Cluster;
		const idx = overlay.addNode(c, group, up);
		overlay.own(c, slots, idx);
	}
	overlay.addLeftover(c, up);
	overlay.resync(c);
	return c;
}
function split(host, groupId, groups, emit = true) {
	const g = host.result.index[groupId];
	if (!g || g.children.length > 0 || !groups.length) return;
	addCustomGroups(host, groupId, groups, emit);
}
function delCustomGroups(host, targetGroupId, emit) {
	const overlay = host.overlay;
	const node = overlay.nodeOf(targetGroupId);
	const c = node ? node.c : overlay.container(targetGroupId);
	if (!c) return;
	overlay.killChildren(c, node ? node.idx : 0);
	overlay.resync(c);
	finalise(host, emit, overlay.containerGroups(c));
}
function clearCustomGroups(host, emit) {
	const overlay = host.overlay;
	for (const parentId of Array.from(overlay.byGroup.keys())) overlay.dropContainer(parentId);
	finalise(host, emit);
}
function moveImagesToGroup(host, fromGroupId, toGroupId, instanceIds, emit = true) {
	if (fromGroupId === toGroupId) return;
	const from = host.result.index[fromGroupId];
	const to = host.result.index[toGroupId];
	if (!from || !to || !instanceIds.length) return;
	const overlay = host.overlay;
	const slots = slotsOf(host.result.col, instanceIds);
	if (!slots.length) return;
	const target = overlay.nodeOf(toGroupId);
	const source = overlay.nodeOf(fromGroupId);
	const touched = /* @__PURE__ */ new Set();
	if (target && !overlay.isLive(target.c, target.idx)) return;
	if (target) {
		overlay.own(target.c, slots, target.idx);
		touched.add(target.c.parentId);
	}
	if (source && overlay.isLive(source.c, source.idx) && (!target || source.c !== target.c)) {
		overlay.release(source.c, slots);
		touched.add(source.c.parentId);
	}
	if (!touched.size) return;
	const leaves = new Set([from, to]);
	for (const parentId of touched) {
		const c = overlay.container(parentId);
		if (!c) continue;
		overlay.resync(c);
		for (const g of overlay.containerGroups(c)) leaves.add(g);
	}
	finalise(host, emit, leaves);
}
function renameGroup(host, groupId, name, emit = true) {
	const g = host.result.index[groupId];
	if (!g) return;
	g.name = name;
	if (emit) host.emitResult();
}
function merge(host, groupIds, emit = true) {
	const overlay = host.overlay;
	const nodes = groupIds.map((id) => overlay.nodeOf(id)).filter(Boolean);
	if (nodes.length < 2) return;
	if (nodes.length !== groupIds.length) return;
	if (nodes.some((n) => !overlay.isLive(n.c, n.idx))) return;
	const c = nodes[0].c;
	if (nodes.some((n) => n.c !== c)) return;
	const up = overlay.upOf(c, nodes[0].idx);
	if (nodes.some((n) => overlay.upOf(c, n.idx) !== up)) return;
	const merged = buildGroup(getTmpId(), [], GroupType.Cluster);
	merged.name = "Merged";
	const order = Math.min(...nodes.map((n) => overlay.orderOf(c, n.idx)));
	const idx = overlay.addNode(c, merged, up, false, order);
	for (const n of nodes) overlay.own(c, overlay.ownedSlots(c, n.idx), idx);
	for (const n of nodes) overlay.kill(c, n.idx);
	overlay.resync(c);
	finalise(host, emit, overlay.containerGroups(c));
}
function deletePile(host, groupId, emit = true) {
	const overlay = host.overlay;
	const node = overlay.nodeOf(groupId);
	if (!node) return;
	if (overlay.isLeftover(node.c, node.idx)) return;
	overlay.kill(node.c, node.idx);
	overlay.resync(node.c);
	finalise(host, emit, overlay.containerGroups(node.c));
}
//#endregion
//#region src/core/group/ClusterOverlay.ts
/**
* ClusterOverlay
* The authored side of the cluster view: which pile owns which image.
*
* One ClusterContainer per clustered grouping leaf holds a dense `slot → node index` map plus
* the node table that gives the cluster subtree its shape. Sub-clusters live in the same
* container — depth is carried by the node table's `up` links, not by more containers — so any
* number of levels and piles fits in one flat array per bucket.
*
* A cluster Group's `slots` is DERIVED: resync() refills it from the map after every tree
* rebuild and after every incremental update. Nothing else writes membership, so a filter, a
* sort or a reload cannot lose a pile — the images excluded from a build are simply not visited,
* and the next build that includes them puts them back where their owner says.
*
* Only the operations in ClusterManager / groupOps write the map: own() when someone puts images
* in a pile, release() when they leave the queue for a value, kill() when a pile is dropped. A
* release is reversible — it remembers the pile, so an image the bucket gets back returns to it
* instead of the leftover — and resync is the one place that honours the return. The
* overlay is plain data and is never made reactive — change is signalled by the result version,
* as for the rest of the tree.
*/
function dropFromIndex(i2g, id, groupId) {
	const set = i2g.get(id);
	if (!set) return;
	set.delete(groupId);
	if (set.size == 0) i2g.delete(id);
}
var ClusterContainer = class {
	parentId;
	key;
	owner;
	drained;
	table;
	epoch;
	constructor(parentId, epoch, key = []) {
		this.parentId = parentId;
		this.key = key;
		this.owner = new Uint32Array(0);
		this.drained = new Uint32Array(0);
		this.table = [null];
		this.epoch = epoch;
	}
};
var ClusterOverlay = class {
	host;
	byGroup = /* @__PURE__ */ new Map();
	nodeIndex = /* @__PURE__ */ new Map();
	constructor(host) {
		this.host = host;
	}
	container(parentId) {
		return this.byGroup.get(parentId);
	}
	nodeOf(groupId) {
		return this.nodeIndex.get(groupId);
	}
	targetOf(groupId) {
		const node = this.nodeIndex.get(groupId);
		if (node) return {
			c: node.c,
			up: node.idx
		};
		const c = typeof groupId === "number" ? this.byGroup.get(groupId) : void 0;
		return c ? {
			c,
			up: 0
		} : void 0;
	}
	hasClusters() {
		for (const c of this.byGroup.values()) if (this.liveNodes(c).length) return true;
		return false;
	}
	ensureContainer(parentId) {
		const epoch = this.host.result.col.slotEpoch();
		let c = this.byGroup.get(parentId);
		if (c && c.epoch !== epoch) {
			this.dropContainer(parentId);
			c = void 0;
		}
		if (!c) {
			c = new ClusterContainer(parentId, epoch, [...this.host.result.index[parentId]?.key ?? []]);
			this.byGroup.set(parentId, c);
		}
		return c;
	}
	grow(c) {
		const count = this.host.result.col.slotCount();
		if (c.owner.length >= count) return;
		const next = new Uint32Array(count);
		next.set(c.owner);
		c.owner = next;
		const nextDrained = new Uint32Array(count);
		nextDrained.set(c.drained);
		c.drained = nextDrained;
	}
	addNode(c, group, up, leftover = false, order) {
		const idx = c.table.length;
		c.table.push({
			group,
			up,
			dead: false,
			owned: 0,
			leftover,
			order: order ?? idx
		});
		this.nodeIndex.set(group.id, {
			c,
			idx
		});
		return idx;
	}
	orderOf(c, idx) {
		return c.table[idx]?.order ?? 0;
	}
	own(c, slots, idx) {
		this.grow(c);
		for (const s of slots) {
			if (s < 0 || s >= c.owner.length) continue;
			const prev = c.owner[s];
			if (prev === idx) continue;
			const before = c.table[prev];
			if (before) before.owned--;
			c.owner[s] = idx;
			if (idx && s < c.drained.length) c.drained[s] = 0;
			const after = c.table[idx];
			if (after) after.owned++;
		}
	}
	release(c, slots) {
		this.grow(c);
		for (const s of slots) {
			if (s < 0 || s >= c.owner.length) continue;
			if (c.owner[s]) c.drained[s] = c.owner[s];
		}
		this.own(c, slots, 0);
	}
	restoreDrained(c, slot) {
		const from = c.drained[slot];
		c.drained[slot] = 0;
		if (!from || !c.table[from]) return 0;
		this.own(c, [slot], from);
		return from;
	}
	kill(c, idx) {
		const kids = this.childrenOf(c);
		const walk = (i) => {
			const node = c.table[i];
			if (!node || node.dead) return;
			for (const k of kids[i]) walk(k);
			node.dead = true;
			this.nodeIndex.delete(node.group.id);
			this.detachNode(c, node);
		};
		walk(idx);
	}
	killChildren(c, up) {
		for (const k of this.childrenOf(c)[up] ?? []) this.kill(c, k);
	}
	upOf(c, idx) {
		return c.table[idx]?.up ?? 0;
	}
	isLeftover(c, idx) {
		return c.table[idx]?.leftover === true;
	}
	isLive(c, idx) {
		const node = c.table[idx];
		return !!node && !node.dead;
	}
	dropContainer(parentId) {
		const c = this.byGroup.get(parentId);
		if (!c) return;
		const mine = /* @__PURE__ */ new Set();
		for (const node of c.table) {
			if (!node) continue;
			mine.add(node.group.id);
			this.nodeIndex.delete(node.group.id);
			this.detachNode(c, node);
		}
		this.byGroup.delete(parentId);
		const parent = this.host.result.index[parentId];
		if (!parent) return;
		if (parent.children.length) {
			parent.children = parent.children.filter((child) => !mine.has(child.id));
			for (let i = 0; i < parent.children.length; i++) parent.children[i].parentIdx = i;
			refreshSubGroupType(parent);
		}
		this.addLeafIndex(parent);
	}
	addLeafIndex(group) {
		if (group.children.length) return;
		const ids = this.host.result.col.instanceIds();
		const i2g = this.host.result.imageToGroups;
		for (const s of group.slots) {
			const id = ids[s];
			let set = i2g.get(id);
			if (!set) {
				set = /* @__PURE__ */ new Set();
				i2g.set(id, set);
			}
			set.add(group.id);
		}
	}
	clear() {
		for (const parentId of Array.from(this.byGroup.keys())) this.dropContainer(parentId);
		this.byGroup.clear();
		this.nodeIndex.clear();
	}
	descend(c, levels) {
		if (c.epoch !== this.host.result.col.slotEpoch()) {
			this.dropContainer(c.parentId);
			return;
		}
		const key = c.key.concat(new Array(levels).fill(void 0));
		const toId = this.host.result.valueIndex.get(key);
		const index = this.host.result.index;
		const from = index[c.parentId];
		const to = index[toId];
		if (!to) {
			if (from) {
				this.dropContainer(c.parentId);
				return;
			}
		} else if (from) {
			const stays = new Set(to.slots);
			this.release(c, from.slots.filter((s) => !stays.has(s)));
		}
		this.byGroup.delete(c.parentId);
		if (this.byGroup.has(toId)) this.dropContainer(toId);
		c.parentId = toId;
		c.key = key;
		this.byGroup.set(toId, c);
	}
	resyncAll() {
		this.dropStaleEpochs();
		for (const c of Array.from(this.byGroup.values())) this.resync(c);
	}
	resyncDirty(groupIds) {
		this.dropStaleEpochs();
		let changed = false;
		if (grpDebugOn()) grpLog("6c · cluster.resyncDirty", {
			dirtyGroups: few(groupIds, 30),
			containers: Array.from(this.byGroup.values()).map((c) => {
				const col = this.host.result.col;
				const bucket = this.host.result.index[c.parentId];
				return {
					bucketId: c.parentId,
					matched: groupIds.has(c.parentId),
					piles: this.liveNodes(c).length,
					bucketInTree: !!bucket,
					focusInBucket: grpFocus().filter((id) => {
						const slot = col.slotMap.get(id);
						return slot !== void 0 && !!bucket?.slots.includes(slot);
					})
				};
			})
		});
		for (const c of Array.from(this.byGroup.values())) {
			if (!groupIds.has(c.parentId)) continue;
			if (this.resync(c)) changed = true;
		}
		return changed;
	}
	dropStaleEpochs() {
		const epoch = this.host.result.col.slotEpoch();
		for (const c of Array.from(this.byGroup.values())) if (c.epoch !== epoch) this.dropContainer(c.parentId);
	}
	resync(c) {
		const parent = this.host.result.index[c.parentId];
		const live = this.liveNodes(c);
		const foreign = parent ? this.hasForeignChildren(c, parent) : false;
		if (!parent || foreign) {
			let detached = false;
			for (const idx of live) {
				if (this.host.result.index[c.table[idx].group.id]) detached = true;
				this.detachNode(c, c.table[idx]);
			}
			return detached;
		}
		if (!live.length) {
			this.dropContainer(c.parentId);
			if (parent.children.length) {
				this.host.removeChildren(parent);
				this.addLeafIndex(parent);
				return true;
			}
			return false;
		}
		const before = this.fingerprint(c, parent);
		const ids = this.host.result.col.instanceIds();
		const i2g = this.host.result.imageToGroups;
		for (const node of c.table) {
			if (!node) continue;
			for (const s of node.group.slots) dropFromIndex(i2g, ids[s], node.group.id);
			node.group.slots.length = 0;
		}
		this.ensureLeftovers(c);
		const route = this.buildRoute(c);
		for (const s of parent.slots) {
			let stored = s < c.owner.length ? c.owner[s] : 0;
			if (!stored && s < c.drained.length && c.drained[s]) stored = this.restoreDrained(c, s);
			const leaf = c.table[route[stored]];
			leaf.group.slots.push(s);
			const id = ids[s];
			let set = i2g.get(id);
			if (!set) {
				set = /* @__PURE__ */ new Set();
				i2g.set(id, set);
			}
			set.add(leaf.group.id);
		}
		this.attach(c, parent, route);
		if (parent.children.length) for (const s of parent.slots) dropFromIndex(i2g, ids[s], parent.id);
		if (grpDebugOn()) this.logResync(c, parent, route);
		this.checkInvariants(c, parent);
		return this.fingerprint(c, parent) !== before;
	}
	fingerprint(c, parent) {
		const index = this.host.result.index;
		let h1 = 2166136261;
		let h2 = 2654435769;
		const mix = (v) => {
			const x = v + 1 | 0;
			h1 = Math.imul(h1 ^ x, 16777619) >>> 0;
			h2 = (Math.imul(h2 + x, 2654435761) ^ h2 >>> 15) >>> 0;
		};
		mix(c.table.length);
		mix(parent.children.length);
		for (const node of c.table) {
			if (!node) {
				mix(-1);
				continue;
			}
			const g = node.group;
			mix(g.slots.length);
			for (const s of g.slots) mix(s);
			mix(g.children.length);
			mix(g.parentIdx ?? -1);
			mix(g.depth);
			mix(index[g.id] === g ? 1 : 0);
			mix(g.meta.visibleCount ?? -1);
			mix(g.meta.maskedCount ?? -1);
		}
		return (h1 ^ Math.imul(h2, 31)) >>> 0;
	}
	logResync(c, parent, route) {
		const col = this.host.result.col;
		grpLog("6d · cluster.resync", {
			bucketId: c.parentId,
			bucketSlots: parent.slots.length,
			piles: this.liveNodes(c).map((i) => {
				const node = c.table[i];
				return {
					idx: i,
					id: node.group.id,
					name: node.group.name,
					leftover: node.leftover,
					owned: node.owned,
					visible: node.group.slots.length
				};
			}),
			probe: grpFocus().map((id) => {
				const slot = col.slotMap.get(id);
				if (slot === void 0) return {
					id,
					slot: void 0,
					note: "no slot"
				};
				const inBucket = parent.slots.includes(slot);
				const stored = slot < c.owner.length ? c.owner[slot] : 0;
				const leafIdx = route[stored];
				const leaf = c.table[leafIdx];
				return {
					id,
					slot,
					inBucket,
					ownerNode: stored,
					ownerPile: c.table[stored]?.group.name,
					routedTo: leaf?.group.name,
					routedIsLeftover: leaf?.leftover,
					landedInPile: !!leaf && leaf.group.slots.includes(slot)
				};
			})
		});
	}
	checkInvariants(c, parent) {
		const fail = (rule, detail) => console.error(`[ClusterOverlay] ${rule} broken on bucket ${c.parentId}: ${detail}`);
		let routed = 0;
		const seen = /* @__PURE__ */ new Set();
		const walk = (g) => {
			if (!g.children.length) {
				routed += g.slots.length;
				for (const s of g.slots) {
					if (seen.has(s)) fail("I1", `slot ${s} is in two leaves`);
					seen.add(s);
				}
			} else g.children.forEach(walk);
		};
		parent.children.forEach(walk);
		if (routed !== parent.slots.length) fail("I1", `routed ${routed} of ${parent.slots.length} slots`);
		for (let s = 0; s < c.owner.length; s++) {
			const v = c.owner[s];
			if (v && !c.table[v]) {
				fail("I2", `slot ${s} owned by unknown node ${v}`);
				break;
			}
		}
		const owned = c.table.reduce((sum, n) => sum + (n ? n.owned : 0), 0);
		let counted = 0;
		for (let s = 0; s < c.owner.length; s++) if (c.owner[s]) counted++;
		if (owned !== counted) fail("I3", `authored total ${owned} but ${counted} slots are owned`);
		if (c.epoch !== this.host.result.col.slotEpoch()) fail("I4", "epoch mismatch survived the pass");
		const pos = /* @__PURE__ */ new Map();
		for (let i = 0; i < parent.slots.length; i++) pos.set(parent.slots[i], i);
		const ordered = (g) => {
			if (!g.children.length) {
				for (let i = 1; i < g.slots.length; i++) if ((pos.get(g.slots[i]) ?? -1) <= (pos.get(g.slots[i - 1]) ?? -1)) {
					fail("I5", `group ${g.id} is out of display order`);
					return;
				}
			} else g.children.forEach(ordered);
		};
		parent.children.forEach(ordered);
	}
	buildRoute(c) {
		const kids = this.childrenOf(c);
		const route = new Int32Array(c.table.length);
		for (let v = 0; v < c.table.length; v++) {
			let i = v;
			while (i && (!c.table[i] || c.table[i].dead)) i = c.table[i]?.up ?? 0;
			route[v] = this.leafFrom(c, kids, i);
		}
		return route;
	}
	leafFrom(c, kids, i) {
		let current = i;
		for (let guard = 0; guard <= c.table.length; guard++) {
			const children = current === 0 ? kids[0] : kids[current];
			if (!children.length) return current;
			const leftover = children.find((k) => c.table[k].leftover);
			if (leftover === void 0) return current;
			current = leftover;
		}
		return current;
	}
	ensureLeftovers(c) {
		const kids = this.childrenOf(c);
		const need = [];
		for (let i = 0; i < c.table.length; i++) {
			if (i > 0 && (!c.table[i] || c.table[i].dead)) continue;
			if (!kids[i].length) continue;
			if (kids[i].some((k) => c.table[k].leftover)) continue;
			need.push(i);
		}
		for (const up of need) this.addLeftover(c, up);
	}
	addLeftover(c, up) {
		const group = buildGroup(getTmpId(), [], GroupType.Cluster);
		group.name = "No cluster";
		group.isLeftover = true;
		return this.addNode(c, group, up, true);
	}
	attach(c, parent, route) {
		const kids = this.childrenOf(c);
		const authored = new Int32Array(c.table.length);
		for (let v = 1; v < c.table.length; v++) {
			const node = c.table[v];
			if (node) authored[route[v]] += node.owned;
		}
		const visible = new Int32Array(c.table.length);
		const masked = new Int32Array(c.table.length);
		const count = (i) => {
			if (kids[i].length) for (const k of kids[i]) {
				count(k);
				visible[i] += visible[k];
				masked[i] += masked[k];
			}
			else if (i > 0) {
				visible[i] = c.table[i].group.slots.length;
				masked[i] = Math.max(0, authored[i] - visible[i]);
			}
		};
		count(0);
		const wire = (group, i) => {
			const children = [];
			for (const k of kids[i]) if (visible[k] > 0) children.push(c.table[k].group);
			else this.detachSubtree(c, kids, k);
			for (let idx = 0; idx < children.length; idx++) {
				const child = children[idx];
				child.parent = group;
				child.parentIdx = idx;
				child.depth = group.depth + 1;
				this.host.regsiterGroup(child);
			}
			group.children = children;
			refreshSubGroupType(group);
			for (const k of kids[i]) {
				if (visible[k] <= 0) continue;
				const node = c.table[k];
				node.group.meta.visibleCount = visible[k];
				node.group.meta.maskedCount = masked[k] > 0 ? masked[k] : void 0;
				wire(node.group, k);
			}
		};
		wire(parent, 0);
	}
	hasForeignChildren(c, parent) {
		if (!parent.children.length) return false;
		const mine = /* @__PURE__ */ new Set();
		for (const node of c.table) if (node) mine.add(node.group.id);
		return parent.children.some((child) => !mine.has(child.id));
	}
	liveNodes(c) {
		const res = [];
		for (let i = 1; i < c.table.length; i++) if (c.table[i] && !c.table[i].dead) res.push(i);
		return res;
	}
	childrenOf(c) {
		const kids = [];
		for (let i = 0; i < c.table.length; i++) kids.push([]);
		for (let i = 1; i < c.table.length; i++) {
			const node = c.table[i];
			if (!node || node.dead) continue;
			kids[node.up].push(i);
		}
		for (const list of kids) list.sort((a, b) => {
			const na = c.table[a], nb = c.table[b];
			if (na.leftover !== nb.leftover) return na.leftover ? 1 : -1;
			return na.order - nb.order;
		});
		return kids;
	}
	detachSubtree(c, kids, i) {
		for (const k of kids[i]) this.detachSubtree(c, kids, k);
		this.detachNode(c, c.table[i]);
	}
	detachNode(c, node) {
		const result = this.host.result;
		const ids = this.host.result.col.instanceIds();
		for (const s of node.group.slots) dropFromIndex(result.imageToGroups, ids[s], node.group.id);
		node.group.slots.length = 0;
		node.group.children = [];
		node.group.meta.maskedCount = void 0;
		node.group.meta.visibleCount = void 0;
		if (result.index[node.group.id] === node.group) delete result.index[node.group.id];
		result.pileIndex.delete(node.group.id);
	}
	ownedSlots(c, idx) {
		const subtree = new Set([idx]);
		const kids = this.childrenOf(c);
		const walk = (i) => {
			for (const k of kids[i]) {
				subtree.add(k);
				walk(k);
			}
		};
		walk(idx);
		const res = [];
		for (let s = 0; s < c.owner.length; s++) if (subtree.has(c.owner[s])) res.push(s);
		return res;
	}
	visibleSlots(group) {
		return groupSlots(group);
	}
	containerGroups(c) {
		const res = [];
		const parent = this.host.result.index[c.parentId];
		if (parent) res.push(parent);
		for (const node of c.table) if (node) res.push(node.group);
		return res;
	}
};
//#endregion
//#region src/core/group/ClusterManager.ts
/**
* ClusterManager
* Owns the cluster view's overlay: the authored membership (ClusterOverlay) and every
* structural cluster op (cluster / sub-cluster / move / merge / delete / rename). Extracted
* out of GroupManager so the engine stays a pure property-tree builder.
*
* It also owns the clustering ACTION end to end (`cluster()`): resolving the target group's
* images, running the action function, and grafting the result. A caller — a button in a
* virtualized scroller line — only names the group and the function; it never awaits, never
* holds the result, and may unmount at any point without the clusters being lost. Pending
* state lives here too (`runs`, keyed by target group) so a remounted button renders the run
* it did not start.
*
* It is the GroupOpsHost passed to group/groupOps.ts: it owns the overlay and delegates the
* low-level tree-mutation primitives (setChildGroup / regsiterGroup / buildOrdinalRanges / …)
* back to the tree layer via a ClusterOpsHost (the GroupManager). Typed against the interface,
* not the class, so there is no import cycle.
*
* Piles are grafted as real Group nodes into the property tree, which is what keeps rendering,
* scrolling, iteration and selection free of any per-frame derivation (cluster_view_goals.md).
* What they contain is derived from the map: `resyncAll` after a rebuild, `resyncDirty` after an
* incremental update, and a resync inside each structural op.
*/
function clusterErrorText(code) {
	switch (code) {
		case "not-a-leaf": return "this group is already divided by a property";
		case "group-gone": return "the group was gone when the result came back";
		case "no-groups": return "the function returned no groups";
		default: return code;
	}
}
var ClusterManager = class {
	host;
	overlay;
	emptyBucketId = null;
	runs = /* @__PURE__ */ reactive({});
	onCluster = new EventEmitter();
	nextToken = 1;
	pendingLevels = 0;
	constructor(host) {
		this.host = host;
		this.overlay = new ClusterOverlay(host);
	}
	async cluster(targetGroupId, req) {
		const target = this.host.result?.index?.[targetGroupId];
		if (!target) return "group-gone";
		delete this.runs[targetGroupId];
		const token = this.nextToken++;
		if ((target.children ?? []).some((c) => c.type !== GroupType.Cluster)) return this.failRun(targetGroupId, token, req.funcId, req.hook ?? "group", "not-a-leaf");
		this.runs[targetGroupId] = {
			token,
			funcId: req.funcId,
			hook: req.hook ?? "group",
			running: true
		};
		try {
			const ids = this.host.result.col.instanceIds();
			const instanceIds = this.overlay.visibleSlots(target).map((slot) => ids[slot]);
			const ctx = levelContext(this.host.result.col.rowKind, instanceIds);
			const { groups } = await useActionStore().executeAction(req.funcId, req.hook ?? "group", ctx, req.inputs);
			if (this.runs[targetGroupId]?.token !== token) return;
			const current = this.host.result?.index?.[targetGroupId];
			if (!current) return this.failRun(targetGroupId, token, req.funcId, req.hook ?? "group", "group-gone");
			if (current.children.some((c) => c.type !== GroupType.Cluster)) return this.failRun(targetGroupId, token, req.funcId, req.hook ?? "group", "not-a-leaf");
			if (!groups?.length) return this.failRun(targetGroupId, token, req.funcId, req.hook ?? "group", "no-groups");
			this.applyClusters(targetGroupId, groups);
			delete this.runs[targetGroupId];
			this.onCluster.emit({
				targetGroupId,
				groups
			});
			return;
		} catch (e) {
			console.error(e);
			if (this.runs[targetGroupId]?.token === token) return this.failRun(targetGroupId, token, req.funcId, req.hook ?? "group", String(e));
			return;
		}
	}
	failRun(targetGroupId, token, funcId, hook, error) {
		this.runs[targetGroupId] = {
			token,
			funcId,
			hook,
			running: false,
			error
		};
		console.warn(`cluster: ${funcId} on group ${targetGroupId} failed \u2014 ${clusterErrorText(error)}`);
		return error;
	}
	isClustering(groupId, hook) {
		const run = this.runs[groupId];
		return run?.running === true && (hook === void 0 || run.hook === hook);
	}
	clusterError(groupId) {
		const run = this.runs[groupId];
		return run && !run.running ? run.error : void 0;
	}
	pruneRuns() {
		for (const key of Object.keys(this.runs)) {
			const id = Number(key);
			if (this.runs[id].running) continue;
			if (!this.host.result?.index?.[id]) delete this.runs[id];
		}
	}
	applyClusters(targetGroupId, groups) {
		this.addCustomGroups(targetGroupId, groups, true);
		this.host.openGroup(targetGroupId, true);
	}
	get result() {
		return this.host.result;
	}
	setChildGroup(parent, groups) {
		this.host.setChildGroup(parent, groups);
	}
	removeChildren(group) {
		this.host.removeChildren(group);
	}
	regsiterGroup(group) {
		this.host.regsiterGroup(group);
	}
	buildOrdinalRanges() {
		this.host.buildOrdinalRanges();
	}
	applyPiles(only) {
		this.host.applyPiles(only);
	}
	emitResult() {
		this.host.emitResult();
	}
	openGroup(groupId, emit) {
		this.host.openGroup(groupId, emit);
	}
	addCustomGroups(targetGroupId, groups, emit) {
		addCustomGroups(this, targetGroupId, groups, emit);
	}
	moveImagesToGroup(fromGroupId, toGroupId, instanceIds, emit = true) {
		moveImagesToGroup(this, fromGroupId, toGroupId, instanceIds, emit);
	}
	renameGroup(groupId, name, emit = true) {
		renameGroup(this, groupId, name, emit);
	}
	delCustomGroups(targetGroupId, emit) {
		delCustomGroups(this, targetGroupId, emit);
	}
	clearCustomGroups(emit) {
		clearCustomGroups(this, emit);
	}
	split(groupId, groups, emit = true) {
		split(this, groupId, groups, emit);
	}
	merge(groupIds, emit = true) {
		merge(this, groupIds, emit);
	}
	deletePile(groupId, emit = true) {
		deletePile(this, groupId, emit);
	}
	resyncAll() {
		this.applyDescents();
		this.pruneRuns();
		this.overlay.resyncAll();
	}
	deferDescent() {
		this.pendingLevels++;
	}
	applyDescents() {
		const levels = this.pendingLevels;
		this.pendingLevels = 0;
		if (!levels) return;
		for (const c of Array.from(this.overlay.byGroup.values())) {
			const from = c.parentId;
			this.overlay.descend(c, levels);
			if (this.emptyBucketId === from) this.emptyBucketId = this.overlay.container(c.parentId) === c ? c.parentId : null;
		}
	}
	resyncDirty(groupIds) {
		return this.overlay.resyncDirty(groupIds);
	}
	clear() {
		this.overlay.clear();
		this.pendingLevels = 0;
		this.emptyBucketId = null;
		for (const key of Object.keys(this.runs)) delete this.runs[key];
		this.nextToken++;
	}
	clusterEmptyBucket(bucketId, groups, emit = true) {
		if (!this.host.result.index[bucketId]) return;
		this.emptyBucketId = bucketId;
		this.addCustomGroups(bucketId, groups, emit);
	}
	drain(groupId, instanceIds, emit = true) {
		if (!this.host.result.index[groupId] || !instanceIds.length) return;
		const target = this.overlay.targetOf(groupId);
		if (!target) return;
		const col = this.host.result.col;
		const slots = [];
		for (const id of instanceIds) {
			const s = col.slotMap.get(id);
			if (s !== void 0) slots.push(s);
		}
		if (!slots.length) return;
		if (grpDebugOn()) grpLog("5b · cluster.drain → release", {
			fromGroupId: groupId,
			bucketId: target.c.parentId,
			instances: instanceIds.slice(0, 20),
			slots: slots.slice(0, 20),
			ownerBefore: slots.slice(0, 20).map((s) => {
				const idx = s < target.c.owner.length ? target.c.owner[s] : 0;
				const node = target.c.table[idx];
				return {
					slot: s,
					nodeIdx: idx,
					pile: node?.group.name,
					leftover: node?.leftover
				};
			})
		});
		this.overlay.release(target.c, slots);
		this.overlay.resync(target.c);
		this.host.applyPiles(this.overlay.containerGroups(target.c));
		setOrder(this.host.result.root);
		this.host.buildOrdinalRanges();
		if (emit) this.host.emitResult();
	}
};
//#endregion
//#region src/core/group/slotOrder.ts
function slotPosition(slot, p) {
	const v = slot <= p.maxSlot ? p.posArr[slot] : -1;
	return v >= 0 ? v : p.count + slot;
}
/**
* Order `slots` in place, knowing that `slots[0 .. appendedFrom)` was already in display order
* before the edit and `slots[appendedFrom ..]` was appended by it.
*
* Result is element-for-element what `slots.sort((a, b) => pos(a) - pos(b))` produces:
*  - the prefix is checked, not assumed — a prefix that is not ordered falls back to that
*    exact sort, so a group whose array was written by some other path is still fixed
*  - ties (two entries with the same position, i.e. the same slot listed twice) keep their
*    original relative order, because the merge takes from the appended tail only when the
*    prefix entry is strictly smaller — the same result as the stable sort it replaces
*
* Cost is O(k log k + n) with one position lookup per element, against O(n log n) with two
* lookups per comparison. Nothing is copied when nothing was appended.
*/
function orderSlots(slots, appendedFrom, p) {
	const n = slots.length;
	if (n < 2) return;
	const cut = appendedFrom < 0 ? 0 : appendedFrom > n ? n : appendedFrom;
	let prev = cut > 0 ? slotPosition(slots[0], p) : 0;
	for (let i = 1; i < cut; i++) {
		const cur = slotPosition(slots[i], p);
		if (cur < prev) {
			slots.sort((a, b) => slotPosition(a, p) - slotPosition(b, p));
			return;
		}
		prev = cur;
	}
	if (cut == n) return;
	const tail = slots.slice(cut);
	tail.sort((a, b) => slotPosition(a, p) - slotPosition(b, p));
	let i = cut - 1;
	let j = tail.length - 1;
	let out = n - 1;
	let pa = i >= 0 ? slotPosition(slots[i], p) : 0;
	let pb = slotPosition(tail[j], p);
	while (j >= 0) if (i >= 0 && pa > pb) {
		slots[out--] = slots[i--];
		if (i >= 0) pa = slotPosition(slots[i], p);
	} else {
		slots[out--] = tail[j--];
		if (j >= 0) pb = slotPosition(tail[j], p);
	}
}
//#endregion
//#region src/core/GroupManager.ts
/**
* GroupManager
* Builds a Group tree from an Int32Array of sorted slot indices (pre-sorted by SortManager).
*
* Key invariants:
*  - Group.slots: number[]         — column-store slot indices
*  - GroupTree.orderedIds           — instance IDs in DFS display order (invalidated by each structural
*                                     change, rebuilt lazily on read — see GroupResult.ensureOrderedIds)
*  - GroupValueIndex is persistent  — group IDs are stable across rebuilds (view state preserved)
*  - imageToGroups: Map<instanceId, Set<leafGroupId>>  — O(1) lookup and delete
*  - computePropertySubGroup pre-buckets slots before key construction — zero per-slot spread allocations
*  - Date bucketing uses epoch-ms integer arithmetic — zero Date allocations in scan loop
*/
var GroupManager = class {
	state;
	result;
	clusters;
	nav;
	_posArr;
	_posMaxSlot;
	_posCount = 0;
	_rebuildingTree = false;
	_leafGroups = [];
	onStateChange;
	scoreSource = () => void 0;
	get version() {
		return this.result.version;
	}
	get onResultChange() {
		return this.result.onResultChange;
	}
	get selectionNamespace() {
		return this.nav.selectionNamespace;
	}
	get groupState() {
		return this.state;
	}
	get rowKind() {
		return this.result.rowKind;
	}
	set rowKind(kind) {
		this.result.rowKind = kind;
	}
	get col() {
		return this.result.col;
	}
	get groupBy() {
		const levels = this.appliedLevels();
		if (levels.length && this.state.options[levels[levels.length - 1]]?.cards) levels.pop();
		return levels;
	}
	appliedLevels() {
		const props = useDataStore().properties;
		return this.state.groupBy.filter((id) => propertyApplies(this.rowKind, props[id] ?? {}));
	}
	get cardLevel() {
		const levels = this.appliedLevels();
		const propertyId = levels[levels.length - 1];
		const option = propertyId === void 0 ? void 0 : this.state.options[propertyId];
		if (!option?.cards) return null;
		return {
			propertyId,
			sort: option.type === GroupSortType.Size ? "size" : "first",
			direction: option.direction ?? SortDirection.Descending,
			view: option.cardView ?? "single"
		};
	}
	get uniqueImageProp() {
		return FieldId.hash;
	}
	get stacked() {
		const key = this.uniqueImageProp;
		return key != null && this.cardLevel?.propertyId === key;
	}
	isLockedLevel(propertyId) {
		return this.stacked && propertyId === this.uniqueImageProp;
	}
	cardEntry() {
		const last = this.state.groupBy[this.state.groupBy.length - 1];
		return last !== void 0 && this.state.options[last]?.cards ? last : void 0;
	}
	constructor(state) {
		if (state) this.state = /* @__PURE__ */ reactive(state);
		else this.state = /* @__PURE__ */ reactive(createGroupState());
		this.result = new GroupResult();
		normalizeGroupState(this.state, this.uniqueImageProp);
		this.clusters = new ClusterManager(this);
		this.nav = new GroupNavigator(this.result);
		this._posArr = new Int32Array(0);
		this._posMaxSlot = 0;
		this.onStateChange = new EventEmitter();
	}
	emitResult() {
		this.result.emitResult();
	}
	getRequiredColumns() {
		const cols = [...this.groupBy];
		const cards = this.cardLevel;
		if (cards && cards.propertyId !== FieldId.hash) cols.push(cards.propertyId);
		return cols;
	}
	async _ensureColumns() {
		const col = this.col;
		await Promise.all(this.getRequiredColumns().map((id) => col.requireFullColumn(id)));
	}
	async group(slots, emit) {
		normalizeGroupState(this.state, this.uniqueImageProp);
		await this._ensureColumns();
		const data = useDataStore();
		let maxSlot = 0;
		for (let i = 0; i < slots.length; i++) if (slots[i] > maxSlot) maxSlot = slots[i];
		this._posArr = new Int32Array(maxSlot + 1).fill(-1);
		for (let i = 0; i < slots.length; i++) this._posArr[slots[i]] = i;
		this._posMaxSlot = maxSlot;
		this._posCount = slots.length;
		const lastIndex = this.result.index ?? {};
		this.result.root = buildRoot(Array.from(slots));
		this.result.index = {};
		this.result.imageToGroups = /* @__PURE__ */ new Map();
		this.result.pileIndex = /* @__PURE__ */ new Map();
		this._leafGroups = [];
		this.regsiterGroup(this.result.root);
		this._rebuildingTree = true;
		if (this.groupBy.length > 0) this.computePropertySubGroup(this.result.root, this.groupBy, data.properties, data.tags);
		this._rebuildingTree = false;
		const ids = this.col.instanceIds();
		const leafGroups = this.groupBy.length > 0 ? this._leafGroups : [this.result.root];
		for (const g of leafGroups) for (const s of g.slots) {
			const id = ids[s];
			let set = this.result.imageToGroups.get(id);
			if (!set) {
				set = /* @__PURE__ */ new Set();
				this.result.imageToGroups.set(id, set);
			}
			set.add(g.id);
		}
		grpLog("6e · full rebuild → cluster.resyncAll");
		this.clusters.resyncAll();
		this.applyPiles();
		for (const id of Object.keys(this.result.index)) {
			const group = this.result.index[id];
			if (lastIndex[id]) group.view = lastIndex[id].view;
		}
		setOrder(this.result.root);
		this.buildOrdinalRanges();
		if (emit) this.emitResult();
		return this.result;
	}
	buildOrdinalRanges() {
		this.result.buildOrdinalRanges();
	}
	addUpdatedToGroups(slots, joined, appendedFrom, newToTree) {
		if (!this.result.root) {
			this.group(slots);
			return;
		}
		const data = useDataStore();
		if (this.groupBy.length > 0) {
			const tagParentsByProp = {};
			for (const propId of this.groupBy) {
				const property = data.properties[propId];
				if (!isTag(property?.type) || !property.tags) continue;
				const map = {};
				for (const tag of objValues(property.tags)) {
					map[tag.id] = new Set(tag.allParents);
					map[tag.id].add(tag.id);
				}
				tagParentsByProp[propId] = map;
			}
			for (let i = 0; i < slots.length; i++) this.addInstanceToGroups(slots[i], data.properties, data.tags, tagParentsByProp, joined, appendedFrom);
			if (newToTree?.size) {
				const root = this.result.root;
				let appended = false;
				for (let i = 0; i < slots.length; i++) {
					if (!newToTree.has(slots[i])) continue;
					if (!appended) {
						appended = true;
						if (appendedFrom && !appendedFrom.has(root.id)) appendedFrom.set(root.id, root.slots.length);
					}
					root.slots.push(slots[i]);
				}
				if (appended) {
					root.dirty = true;
					joined?.add(root.id);
				}
			}
		} else {
			if (slots.length && appendedFrom && !appendedFrom.has(this.result.root.id)) appendedFrom.set(this.result.root.id, this.result.root.slots.length);
			for (let i = 0; i < slots.length; i++) this.result.root.slots.push(slots[i]);
			this.result.root.dirty = true;
			joined?.add(this.result.root.id);
		}
	}
	addInstanceToGroups(slot, properties, tags, tagParentsByProp, joined, appendedFrom) {
		const col = this.col;
		let previousKeys = [];
		for (const propId of this.groupBy) {
			const property = properties[propId];
			const option = this.state.options[property.id];
			let value = col.readSlot(propId, slot);
			value = valueParser[property.type](value);
			const tagWithParents = tagParentsByProp[propId] ?? {};
			let intervalEnd;
			if (property.type == PropertyType.date) {
				const bucketKey = dateBucketKey(value, option.stepSize, option.stepUnit);
				if (bucketKey !== void 0) {
					intervalEnd = dateBucketRange(bucketKey, option.stepSize, option.stepUnit).last;
					value = bucketKey;
				} else value = void 0;
			}
			let values = Array.isArray(value) ? value : [value];
			if (isTag(property.type) && values[0] !== void 0) {
				const withParents = /* @__PURE__ */ new Set();
				for (const v of values) {
					if (!v) continue;
					const parents = tagWithParents[v];
					if (!parents) continue;
					for (const p of parents) withParents.add(p);
				}
				values = Array.from(withParents);
			}
			if (isTag(property.type) && values.length === 0) {
				if (grpDebugOn()) grpLog("6b · empty tag list → empty bucket", {
					slot,
					propId,
					value
				});
				values = [void 0];
			}
			if (values.length === 0) {
				if (grpDebugOn()) grpLog("6 · NO KEY for slot — it will join no group", {
					slot,
					propId,
					type: property.type,
					value,
					isArray: Array.isArray(value),
					length: Array.isArray(value) ? value.length : void 0
				});
			}
			if (previousKeys.length == 0) previousKeys = values.map((v) => [v]);
			else {
				const newKeys = [];
				for (const prevK of previousKeys) for (const val of values) newKeys.push([...prevK, val]);
				previousKeys = newKeys;
			}
			for (const key of previousKeys) {
				const groupId = this.result.valueIndex.get(key);
				if (!this.result.index[groupId]) {
					const group = buildGroup(groupId, [], GroupType.Property);
					group.key = [...key];
					let realValue = key[key.length - 1];
					if (property.type == PropertyType.date && typeof realValue === "number") {
						const range = dateBucketRange(realValue, option.stepSize, option.stepUnit);
						realValue = range.first;
						intervalEnd = range.last;
					}
					group.meta.propertyValues = [{
						propertyId: property.id,
						value: realValue,
						valueEnd: intervalEnd,
						unit: option.stepUnit
					}];
					this.regsiterGroup(group);
					if (key.length == 1) {
						this.addChildGroup(this.result.root, group);
						this.result.root.dirty = true;
					} else {
						const parentId = this.result.valueIndex.get(key.slice(0, -1));
						const parent = this.result.index[parentId];
						this.addChildGroup(parent, group);
						parent.dirty = true;
					}
				}
				const group = this.result.index[groupId];
				if (appendedFrom && !appendedFrom.has(groupId)) appendedFrom.set(groupId, group.slots.length);
				group.slots.push(slot);
				group.dirty = true;
				joined?.add(groupId);
			}
		}
	}
	sortGroups(emit) {
		if (!this.result.root) return;
		for (const group of Object.values(this.result.index)) {
			if (group.subGroupType != GroupType.Property) continue;
			if (group.children.length == 0) continue;
			sortGroup(group, this.state.options[group.children[0].meta.propertyValues[0].propertyId]);
		}
		this.applyPiles();
		setOrder(this.result.root);
		this.buildOrdinalRanges();
		if (emit) this.emitResult();
	}
	slotPositions() {
		return {
			posArr: this._posArr,
			maxSlot: this._posMaxSlot,
			count: this._posCount
		};
	}
	saveImagesToGroup(group) {
		if (this._rebuildingTree) return;
		const ids = this.col.instanceIds();
		for (const s of group.slots) {
			const id = ids[s];
			let set = this.result.imageToGroups.get(id);
			if (!set) {
				set = /* @__PURE__ */ new Set();
				this.result.imageToGroups.set(id, set);
			}
			set.add(group.id);
		}
	}
	applyPiles(only) {
		const cards = this.cardLevel;
		if (!cards) {
			if (this.result.pileIndex.size) this.result.pileIndex = /* @__PURE__ */ new Map();
			return;
		}
		const col = this.col;
		col.instanceIds();
		const opts = {
			sort: cards.sort,
			direction: cards.direction
		};
		const piles = cards.propertyId === FieldId.hash ? (slots) => computeContentPiles(slots, col.contentIds(), opts) : (slots) => computePiles(slots, (s) => pileKey(col.readSlot(cards.propertyId, s)), opts);
		const recompute = (group) => {
			if (!group || this.result.index[group.id] !== group || group.children.length > 0) {
				if (group) this.result.pileIndex.delete(group.id);
				return;
			}
			const pile = piles(group.slots);
			if (pile) this.result.pileIndex.set(group.id, pile);
			else this.result.pileIndex.delete(group.id);
		};
		if (only) {
			for (const group of only) recompute(group);
			return;
		}
		this.result.pileIndex = /* @__PURE__ */ new Map();
		for (const group of Object.values(this.result.index)) recompute(group);
	}
	hasResult() {
		return this.result.root != void 0;
	}
	clear(emit) {
		this.result.clear();
		this.nav.clearSelection();
		this.clusters.clear();
		this._posArr = new Int32Array(0);
		this._posMaxSlot = 0;
		if (emit) this.emitResult();
	}
	async emptyRoot(emit) {
		this.clear();
		await this.group(new Int32Array(0), emit);
	}
	verifyState(properties) {
		normalizeGroupState(this.state, this.uniqueImageProp);
		const filtered = this.state.groupBy.filter((id) => properties[id] && properties[id].id != -999999999);
		this.state.groupBy.length = 0;
		filtered.forEach((id) => this.state.groupBy.push(id));
		Object.keys(this.state.options).filter((id) => !properties[Number(id)] || properties[Number(id)].id == -999999999).forEach((id) => delete this.state.options[Number(id)]);
		for (const id of this.state.groupBy) if (!this.state.options[id]) this.state.options[id] = buildGroupOption(id, properties);
	}
	removeChildren(group) {
		const detach = (c) => {
			c.children.forEach(detach);
			delete this.result.index[c.id];
			if (c.key.length) this.result.valueIndex.delete(c.key);
			this.result.pileIndex.delete(c.id);
			this.removeImageToGroups(c);
		};
		group.children.forEach(detach);
		group.children.length = 0;
		group.subGroupType = void 0;
	}
	async update(emit) {
		if (!this.result.root) return;
		await this.group(new Int32Array(this.result.root.slots), emit);
	}
	updateSelection(updated, removed) {
		const col = this.col;
		if (grpDebugOn()) {
			const props = useDataStore().properties;
			grpLog("4 · group.updateSelection in", {
				updated: updated.size,
				removed: removed.size,
				groupBy: [...this.groupBy],
				probe: few(updated, 5).map((id) => {
					const slot = col.slotMap.get(id);
					return {
						id,
						slot,
						groupsBefore: [...this.result.imageToGroups.get(id) ?? []],
						values: this.groupBy.map((propId) => {
							const raw = slot !== void 0 ? col.readSlot(propId, slot) : void 0;
							const parsed = valueParser[props[propId]?.type]?.(raw);
							return {
								propId,
								type: props[propId]?.type,
								raw,
								rawIsArray: Array.isArray(raw),
								rawLength: Array.isArray(raw) ? raw.length : void 0,
								parsed,
								emptyArray: Array.isArray(parsed) && parsed.length === 0
							};
						})
					};
				})
			});
		}
		this.result.pileIndex = /* @__PURE__ */ new Map();
		const oldGroupIds = /* @__PURE__ */ new Map();
		for (const id of updated) {
			const set = this.result.imageToGroups.get(id);
			oldGroupIds.set(id, set ? [...set] : []);
		}
		const dirtyGroupIds = /* @__PURE__ */ new Set();
		let removedFromTree = false;
		for (const instanceId of removed) {
			const groups = this.result.imageToGroups.get(instanceId);
			if (!groups?.size) continue;
			removedFromTree = true;
			groups.forEach((g) => dirtyGroupIds.add(g));
		}
		for (const instanceId of updated) this.result.imageToGroups.get(instanceId)?.forEach((g) => dirtyGroupIds.add(g));
		for (const gid of Array.from(dirtyGroupIds)) {
			let parent = this.result.index[gid]?.parent;
			while (parent && !dirtyGroupIds.has(parent.id)) {
				dirtyGroupIds.add(parent.id);
				parent = parent.parent;
			}
		}
		dirtyGroupIds.add(0);
		if (grpDebugOn()) grpLog("5 · dirty groups", few(dirtyGroupIds, 30).map((gid) => {
			const g = this.result.index[gid];
			return g ? {
				id: gid,
				type: g.type,
				value: g.meta?.propertyValues?.[0]?.value,
				slots: g.slots.length
			} : {
				id: gid,
				missingFromIndex: true
			};
		}));
		const ids = col.instanceIds();
		for (const groupId of dirtyGroupIds) {
			const group = this.result.index[groupId];
			if (!group) continue;
			if (group.type == GroupType.Cluster) continue;
			group.dirty = true;
			const isGroupedRoot = group.id === 0 && this.groupBy.length > 0;
			if (isGroupedRoot && removed.size == 0) continue;
			group.slots = group.slots.filter((s) => {
				const id = ids[s];
				if (removed.has(id)) return false;
				return isGroupedRoot ? true : !updated.has(id);
			});
		}
		const updatedSlots = [];
		const newToTree = /* @__PURE__ */ new Set();
		for (const id of updated) {
			const s = col.slotMap.get(id);
			if (s === void 0) continue;
			updatedSlots.push(s);
			if (!oldGroupIds.get(id)?.length) newToTree.add(s);
		}
		const joinedGroupIds = /* @__PURE__ */ new Set();
		const appendedFrom = /* @__PURE__ */ new Map();
		this.addUpdatedToGroups(new Int32Array(updatedSlots), joinedGroupIds, appendedFrom, newToTree);
		for (const group of objValues(this.result.index)) {
			if (group.type == GroupType.Cluster) continue;
			if (group.id !== 0 && group.slots.length == 0) delete this.result.index[group.id];
			const oldLen = group.children.length;
			group.children = group.children.filter((g) => g.type == GroupType.Cluster || g.slots.length > 0);
			if (group.children.length < oldLen) {
				for (let i = 0; i < group.children.length; i++) group.children[i].parentIdx = i;
				group.dirty = true;
			}
		}
		const dropMembership = (id) => {
			const set = this.result.imageToGroups.get(id);
			if (!set) return;
			for (const gid of set) {
				const g = this.result.index[gid];
				if (!g || g.type != GroupType.Cluster) set.delete(gid);
			}
			if (set.size == 0) this.result.imageToGroups.delete(id);
		};
		for (const id of removed) dropMembership(id);
		for (const id of updated) dropMembership(id);
		const positions = this.slotPositions();
		for (const group of objValues(this.result.index)) {
			if (!group.dirty) continue;
			if (group.subGroupType == GroupType.Property) {
				const propChild = group.children.find((c) => c.meta.propertyValues?.[0]);
				if (propChild) {
					const option = this.state.options[propChild.meta.propertyValues[0].propertyId];
					sortGroup(group, option);
				}
			}
			if (group.type != GroupType.Cluster) {
				const cut = appendedFrom.get(group.id);
				orderSlots(group.slots, cut === void 0 ? group.slots.length : cut, positions);
			}
			if (group.children.length == 0 && group.type != GroupType.Cluster) this.saveImagesToGroup(group);
			group.dirty = false;
		}
		for (const id of updated) this.result.imageToGroups.get(id)?.forEach((g) => dirtyGroupIds.add(g));
		for (const gid of joinedGroupIds) dirtyGroupIds.add(gid);
		grpSetFocus(updated);
		const clusterChanged = this.clusters.resyncDirty(dirtyGroupIds);
		setOrder(this.result.root);
		this.applyPiles();
		this.buildOrdinalRanges();
		let structureChanged = removedFromTree || clusterChanged;
		if (!structureChanged) for (const id of updated) {
			const before = oldGroupIds.get(id) ?? [];
			const afterSet = this.result.imageToGroups.get(id);
			if (before.length !== (afterSet?.size ?? 0) || before.some((g) => !afterSet?.has(g))) {
				structureChanged = true;
				break;
			}
		}
		if (grpDebugOn()) grpLog("7 · group.updateSelection out", {
			structureChanged,
			emitted: structureChanged,
			probe: few(updated, 5).map((id) => {
				const slot = col.slotMap.get(id);
				const stillHolding = few(dirtyGroupIds, 60).filter((gid) => slot !== void 0 && this.result.index[gid]?.slots.includes(slot));
				return {
					id,
					slot,
					groupsBefore: oldGroupIds.get(id) ?? [],
					groupsAfter: [...this.result.imageToGroups.get(id) ?? []],
					groupsStillHoldingTheSlot: stillHolding
				};
			})
		});
		if (structureChanged) this.emitResult();
		return this.result;
	}
	setGroupOption(propertyId, option) {
		const data = useDataStore();
		if (!this.state.options[propertyId]) this.state.options[propertyId] = buildGroupOption(propertyId, data.properties);
		if (option) Object.assign(this.state.options[propertyId], option);
		if (!this.state.groupBy.includes(propertyId)) {
			if (this.cardEntry() !== void 0 && !option?.cards) this.state.groupBy.splice(this.state.groupBy.length - 1, 0, propertyId);
			else this.state.groupBy.push(propertyId);
			this.clusters.deferDescent();
		}
		this.onStateChange.emit();
	}
	delGroupOption(propertyId, emit, force = false) {
		if (!force && this.isLockedLevel(propertyId)) return;
		const index = this.state.groupBy.indexOf(propertyId);
		if (index < 0) return;
		const headers = this.groupBy.join();
		this.state.groupBy.splice(index, 1);
		if (this.groupBy.join() === headers) this.refreshPiles(emit);
		else this.clusters.clear();
		this.onStateChange.emit();
	}
	addCustomGroups(targetGroupId, groups, emit) {
		this.clusters.addCustomGroups(targetGroupId, groups, emit);
	}
	moveImagesToGroup(fromGroupId, toGroupId, instanceIds, emit = true) {
		this.clusters.moveImagesToGroup(fromGroupId, toGroupId, instanceIds, emit);
	}
	renameGroup(groupId, name, emit = true) {
		this.clusters.renameGroup(groupId, name, emit);
	}
	delCustomGroups(targetGroupId, emit) {
		this.clusters.delCustomGroups(targetGroupId, emit);
	}
	clearCustomGroups(emit) {
		this.clusters.clearCustomGroups(emit);
	}
	cluster(targetGroupId, req) {
		return this.clusters.cluster(targetGroupId, req);
	}
	isClustering(groupId, hook) {
		return this.clusters.isClustering(groupId, hook);
	}
	clusterError(groupId) {
		return this.clusters.clusterError(groupId);
	}
	split(groupId, groups, emit = true) {
		this.clusters.split(groupId, groups, emit);
	}
	merge(groupIds, emit = true) {
		this.clusters.merge(groupIds, emit);
	}
	deletePile(groupId, emit = true) {
		this.clusters.deletePile(groupId, emit);
	}
	refreshPiles(emit) {
		if (!this.result.root) return;
		this.applyPiles();
		this.buildOrdinalRanges();
		if (emit) this.emitResult();
	}
	/**
	* Draw a grouped level as cards (one packed image per group) or as headers again. Only the
	* last level can be cards, so turning one on moves it to the end of groupBy and turns any
	* other card level off. Returns true when the header levels changed, so the tree must be
	* built again (a CollectionManager does it on its own: it watches the header levels).
	*/
	setCards(propertyId, cards, emit) {
		if (this.stacked && (cards ? propertyId !== this.uniqueImageProp : this.isLockedLevel(propertyId))) return false;
		const headers = this.groupBy.join();
		if (!this.state.options[propertyId]) this.state.options[propertyId] = buildGroupOption(propertyId, useDataStore().properties);
		if (cards) {
			for (const id of this.state.groupBy) if (id !== propertyId && this.state.options[id]?.cards) delete this.state.options[id].cards;
			const i = this.state.groupBy.indexOf(propertyId);
			if (i >= 0) this.state.groupBy.splice(i, 1);
			this.state.groupBy.push(propertyId);
			this.state.options[propertyId].cards = true;
		} else delete this.state.options[propertyId].cards;
		const rebuild = this.groupBy.join() !== headers;
		if (!rebuild) this.refreshPiles(emit);
		else if (cards) this.clusters.clear();
		else this.clusters.deferDescent();
		this.onStateChange.emit();
		return rebuild;
	}
	setStacked(value, emit) {
		if (this.stacked == value) return;
		const imageProp = this.uniqueImageProp;
		if (value) {
			if (this.state.groupBy.includes(imageProp)) {
				this.setCards(imageProp, true, emit);
				return;
			}
			const headers = this.groupBy.join();
			for (const id of this.state.groupBy) if (this.state.options[id]?.cards) delete this.state.options[id].cards;
			this.state.options[imageProp] = {
				...this.state.options[imageProp] ?? {},
				...contentCardOption()
			};
			this.state.groupBy.push(imageProp);
			if (this.groupBy.join() !== headers) this.clusters.deferDescent();
			else this.refreshPiles(emit);
			this.onStateChange.emit();
		} else this.delGroupOption(imageProp, emit, true);
	}
	toggleGroup(groupId, emit) {
		this.nav.toggleGroup(groupId, emit);
	}
	openGroup(groupId, emit) {
		this.nav.openGroup(groupId, emit);
	}
	closeGroup(groupId, emit) {
		this.nav.closeGroup(groupId, emit);
	}
	getGroupIterator(groupId, options) {
		return this.result.getGroupIterator(groupId, options);
	}
	getImageIterator(groupId, imageIdx, options) {
		return this.result.getImageIterator(groupId, imageIdx, options);
	}
	findImageIterator(groupId, imageId) {
		return this.result.findImageIterator(groupId, imageId);
	}
	setChildGroup(parent, groups) {
		this.removeChildren(parent);
		for (const group of groups) {
			group.parentIdx = parent.children.length;
			group.parent = parent;
			group.depth = parent.depth + 1;
			parent.children.push(group);
			this.regsiterGroup(group);
			this.saveImagesToGroup(group);
		}
		refreshSubGroupType(parent);
	}
	addChildGroup(parent, group) {
		group.parentIdx = parent.children.length;
		group.parent = parent;
		group.depth = parent.depth + 1;
		parent.children.push(group);
		this.regsiterGroup(group);
		this.saveImagesToGroup(group);
		refreshSubGroupType(parent);
		this.removeImageToGroups(parent);
	}
	regsiterGroup(group) {
		this.result.index[group.id] = group;
		if (!group.scores) {
			const scores = this.scoreSource();
			if (scores) group.scores = scores;
		}
	}
	computePropertySubGroup(group, groupBy, properties, tags) {
		const col = this.col;
		const property = properties[groupBy[0]];
		const option = this.state.options[property.id];
		const isDateType = property.type === PropertyType.date;
		const isTagType = isTag(property.type);
		const { buf: rawBuf, index: rawIdx } = col.rawColumn(property.id);
		const parser = !isDateType && !isTagType ? valueParser[property.type] : null;
		const tagWithParents = {};
		if (isTagType && property.tags) for (const tag of objValues(property.tags)) {
			tagWithParents[tag.id] = new Set(tag.allParents);
			tagWithParents[tag.id].add(tag.id);
		}
		group.subGroupType = GroupType.Property;
		const buckets = /* @__PURE__ */ new Map();
		const bucketMeta = /* @__PURE__ */ new Map();
		for (const s of group.slots) if (isDateType) {
			const raw = rawBuf?.[rawIdx ? rawIdx[s] : s];
			const bk = raw ? dateBucketKey(raw instanceof Date ? raw : new Date(raw), option.stepSize, option.stepUnit) : void 0;
			if (bk !== void 0 && !bucketMeta.has(bk)) {
				const range = dateBucketRange(bk, option.stepSize, option.stepUnit);
				bucketMeta.set(bk, {
					displayVal: range.first,
					intervalEnd: range.last
				});
			}
			let arr = buckets.get(bk);
			if (!arr) {
				arr = [];
				buckets.set(bk, arr);
			}
			arr.push(s);
		} else if (isTagType) {
			const tagIds = rawBuf?.[rawIdx ? rawIdx[s] : s];
			if (!Array.isArray(tagIds) || !tagIds.length) {
				let arr = buckets.get(void 0);
				if (!arr) {
					arr = [];
					buckets.set(void 0, arr);
				}
				arr.push(s);
				continue;
			}
			let placed = false;
			for (const v of tagIds) {
				if (!v) continue;
				const parents = tagWithParents[v];
				if (!parents) continue;
				for (const p of parents) {
					let arr = buckets.get(p);
					if (!arr) {
						arr = [];
						buckets.set(p, arr);
					}
					if (arr.length === 0 || arr[arr.length - 1] !== s) arr.push(s);
					placed = true;
				}
			}
			if (!placed) {
				let arr = buckets.get(void 0);
				if (!arr) {
					arr = [];
					buckets.set(void 0, arr);
				}
				arr.push(s);
			}
		} else {
			let raw = rawBuf?.[rawIdx ? rawIdx[s] : s];
			if (property.type === PropertyType.checkbox && raw === 255) raw = null;
			const kv = parser(raw);
			let arr = buckets.get(kv);
			if (!arr) {
				arr = [];
				buckets.set(kv, arr);
			}
			arr.push(s);
		}
		const subGroups = [];
		for (const [kv, slots] of buckets) {
			const key = group.key.concat([kv]);
			const groupId = this.result.valueIndex.get(key);
			if (!this.result.index[groupId]) {
				const meta = bucketMeta.get(kv);
				const displayVal = meta !== void 0 ? meta.displayVal : kv;
				const intervalEnd = meta?.intervalEnd;
				const newGroup = buildGroup(groupId, [], GroupType.Property);
				newGroup.meta.propertyValues = [{
					propertyId: property.id,
					value: displayVal,
					valueEnd: intervalEnd,
					unit: option.stepUnit
				}];
				newGroup.key = key;
				this.regsiterGroup(newGroup);
				subGroups.push(newGroup);
			}
			const target = this.result.index[groupId];
			for (const s of slots) target.slots.push(s);
		}
		this.setChildGroup(group, subGroups);
		if (groupBy.length > 1) for (const c of subGroups) this.computePropertySubGroup(c, groupBy.slice(1), properties, tags);
		else for (const g of subGroups) this._leafGroups.push(g);
		sortGroup(group, option);
	}
	removeImageToGroups(group) {
		const ids = this.col.instanceIds();
		for (const s of group.slots) {
			const id = ids[s];
			const set = this.result.imageToGroups.get(id);
			if (!set) continue;
			set.delete(group.id);
			if (set.size == 0) this.result.imageToGroups.delete(id);
		}
	}
	setSelectionNamespace(ns) {
		this.nav.setSelectionNamespace(ns);
	}
	clearSelection() {
		this.nav.clearSelection();
	}
	clearLastSelected() {
		this.nav.clearLastSelected();
	}
	selectImageIterator(iterator, shift = false) {
		this.nav.selectImageIterator(iterator, shift);
	}
	unselectImageIterator(iterator) {
		this.nav.unselectImageIterator(iterator);
	}
	toggleImageIterator(iterator, shift = false) {
		this.nav.toggleImageIterator(iterator, shift);
	}
	toggleAll() {
		this.nav.toggleAll();
	}
	unselectImage(imageId) {
		this.nav.unselectImage(imageId);
	}
	selectImage(imageId) {
		this.nav.selectImage(imageId);
	}
	selectImages(imageIds) {
		this.nav.selectImages(imageIds);
	}
	unselectImages(imageIds) {
		this.nav.unselectImages(imageIds);
	}
	isGroupSelected(group) {
		return this.nav.isGroupSelected(group);
	}
	selectGroup(group) {
		this.nav.selectGroup(group);
	}
	unselectGroup(group) {
		this.nav.unselectGroup(group);
	}
	selectGroupIterator(iterator, shift = false) {
		this.nav.selectGroupIterator(iterator, shift);
	}
	unselectGroupIterator(iterator) {
		this.nav.unselectGroupIterator(iterator);
	}
	toggleGroupIterator(iterator, shift = false) {
		this.nav.toggleGroupIterator(iterator, shift);
	}
};
//#endregion
//#region src/core/CollectionManager.ts
function createCollectionState() {
	return {
		autoReload: true,
		rowKind: "content"
	};
}
var RELOAD_PRIORITY = {
	filter: 4,
	sort: 3,
	group: 2,
	sortGroups: 1
};
var RELOAD_DEBOUNCE_MS = 50;
function maxReloadKind(a, b) {
	if (!a) return b;
	return RELOAD_PRIORITY[a] >= RELOAD_PRIORITY[b] ? a : b;
}
var CollectionManager = class {
	state;
	filterManager;
	sortManager;
	groupManager;
	runState;
	onStateChange;
	runToken = 0;
	pendingKind = null;
	reloadTimer = null;
	pending = null;
	reloadDone = null;
	releaseReload = null;
	lastReloadError = null;
	disposed = false;
	stops = [];
	boundUpdateInstances = this.updateInstances.bind(this);
	get rowKind() {
		return this.state.rowKind ?? "instance";
	}
	get source() {
		return rowSource(this.rowKind);
	}
	get col() {
		return this.source.rows;
	}
	applyRowKind() {
		const kind = this.rowKind;
		this.filterManager.rowKind = kind;
		this.sortManager.rowKind = kind;
		this.groupManager.rowKind = kind;
	}
	changeEmitter() {
		const data = useDataStore();
		if (this.rowKind === "content") return data.onContentChange;
		if (this.rowKind === "subcontent") return data.onSubcontentChange;
		return data.onChange;
	}
	/**
	* Switch between instance, content and subcontent rows. Slots and cluster piles belong to one row
	* store, so the result is computed again on the other store. The selection is carried over
	* through the contents (instances → covers, contents → their instances). Filters, sorts
	* and groups are kept: on content rows those on an instance property are skipped.
	*/
	async setRowKind(kind) {
		if (kind === this.rowKind) return;
		this.changeEmitter().removeListener(this.boundUpdateInstances);
		convertSelection(this.rowKind, kind);
		this.groupManager.clearCustomGroups(false);
		if (this.groupManager.stacked) this.groupManager.setStacked(false);
		this.state.rowKind = kind;
		this.applyRowKind();
		this.changeEmitter().addListener(this.boundUpdateInstances);
		this.readyStop?.();
		this.readyStop = this.watchReady();
		this.onStateChange.emit();
	}
	readyStop = null;
	watchReady() {
		const col = this.col;
		return watch(() => col.isReady, (ready) => {
			if (ready) this.update();
		}, { immediate: true });
	}
	constructor(state, filterState, sortState, groupState) {
		const data = useDataStore();
		const ctx = {
			get properties() {
				return data.properties;
			},
			get tags() {
				return data.tags;
			},
			get folders() {
				return data.folders;
			}
		};
		this.filterManager = new FilterManager(ctx, filterState);
		this.sortManager = new SortManager(sortState);
		this.sortManager.scoreSource = () => this.filterManager.scores;
		this.groupManager = new GroupManager(groupState);
		this.groupManager.scoreSource = () => this.filterManager.scores;
		if (state) this.state = state;
		else this.state = /* @__PURE__ */ reactive(createCollectionState());
		this.runState = /* @__PURE__ */ reactive({
			isDirty: false,
			active: true
		});
		this.onStateChange = new EventEmitter();
		this.applyRowKind();
		this.changeEmitter().addListener(this.boundUpdateInstances);
		this.stops.push(watch(() => this.filterManager.state, () => this.requestReload("filter"), { deep: true }));
		this.stops.push(watch(() => this.sortManager.state, () => this.requestReload("sort"), { deep: true }));
		this.stops.push(watch(() => this.groupManager.groupBy.join(","), () => this.requestReload("group")));
		this.stops.push(watch(() => this.groupManager.state.options, () => this.requestReload("sortGroups"), { deep: true }));
		this.stops.push(watch(() => this.groupManager.state.groupBy.map((id) => {
			const o = this.groupManager.state.options[id];
			return `${o?.stepSize}-${o?.stepUnit}`;
		}).join(","), () => this.requestReload("group")));
		this.readyStop = this.watchReady();
	}
	verifyState() {
		const data = useDataStore();
		this.filterManager.verifyState(data.properties, data.folders);
		this.sortManager.verifyState(data.properties);
		this.groupManager.verifyState(data.properties);
	}
	get result() {
		return this.groupManager.result;
	}
	get clusters() {
		return this.groupManager.clusters;
	}
	get version() {
		return this.groupManager.version;
	}
	get groupState() {
		return this.groupManager.state;
	}
	get selectionNamespace() {
		return this.groupManager.selectionNamespace;
	}
	hasResult() {
		return this.groupManager.hasResult();
	}
	emitResult() {
		return this.groupManager.emitResult();
	}
	getRequiredColumns() {
		return this.groupManager.getRequiredColumns();
	}
	getGroupIterator(groupId, options) {
		return this.groupManager.getGroupIterator(groupId, options);
	}
	getImageIterator(groupId, imageIdx, options) {
		return this.groupManager.getImageIterator(groupId, imageIdx, options);
	}
	findImageIterator(groupId, imageId) {
		return this.groupManager.findImageIterator(groupId, imageId);
	}
	setGroupOption(...args) {
		return this.groupManager.setGroupOption(...args);
	}
	delGroupOption(...args) {
		return this.groupManager.delGroupOption(...args);
	}
	setStacked(value, emit) {
		return this.groupManager.setStacked(value, emit);
	}
	setCards(...args) {
		return this.groupManager.setCards(...args);
	}
	get stacked() {
		return this.groupManager.stacked;
	}
	get cardLevel() {
		return this.groupManager.cardLevel;
	}
	sortGroups(emit) {
		return this.groupManager.sortGroups(emit);
	}
	toggleGroup(groupId, emit) {
		return this.groupManager.toggleGroup(groupId, emit);
	}
	openGroup(groupId, emit) {
		return this.groupManager.openGroup(groupId, emit);
	}
	closeGroup(groupId, emit) {
		return this.groupManager.closeGroup(groupId, emit);
	}
	setSelectionNamespace(ns) {
		return this.groupManager.setSelectionNamespace(ns);
	}
	clearSelection() {
		return this.groupManager.clearSelection();
	}
	toggleAll() {
		return this.groupManager.toggleAll();
	}
	toggleGroupIterator(...args) {
		return this.groupManager.toggleGroupIterator(...args);
	}
	toggleImageIterator(...args) {
		return this.groupManager.toggleImageIterator(...args);
	}
	selectImages(imageIds) {
		return this.groupManager.selectImages(imageIds);
	}
	unselectImages(imageIds) {
		return this.groupManager.unselectImages(imageIds);
	}
	isGroupSelected(group) {
		return this.groupManager.isGroupSelected(group);
	}
	addCustomGroups(targetGroupId, groups, emit) {
		return this.groupManager.addCustomGroups(targetGroupId, groups, emit);
	}
	moveImagesToGroup(fromGroupId, toGroupId, instanceIds, emit = true) {
		return this.groupManager.moveImagesToGroup(fromGroupId, toGroupId, instanceIds, emit);
	}
	renameGroup(groupId, name, emit = true) {
		return this.groupManager.renameGroup(groupId, name, emit);
	}
	delCustomGroups(targetGroupId, emit) {
		return this.groupManager.delCustomGroups(targetGroupId, emit);
	}
	clearCustomGroups(emit) {
		return this.groupManager.clearCustomGroups(emit);
	}
	cluster(targetGroupId, req) {
		return this.groupManager.cluster(targetGroupId, req);
	}
	isClustering(groupId, hook) {
		return this.groupManager.isClustering(groupId, hook);
	}
	clusterError(groupId) {
		return this.groupManager.clusterError(groupId);
	}
	get onCluster() {
		return this.groupManager.clusters.onCluster;
	}
	split(groupId, groups, emit = true) {
		return this.groupManager.split(groupId, groups, emit);
	}
	merge(groupIds, emit = true) {
		return this.groupManager.merge(groupIds, emit);
	}
	deletePile(groupId, emit = true) {
		return this.groupManager.deletePile(groupId, emit);
	}
	clusterEmptyBucket(bucketId, groups, emit = true) {
		return this.groupManager.clusters.clusterEmptyBucket(bucketId, groups, emit);
	}
	drainCluster(groupId, instanceIds, emit = true) {
		return this.groupManager.clusters.drain(groupId, instanceIds, emit);
	}
	setAutoReload(value) {
		this.state.autoReload = value;
		this.onStateChange.emit();
	}
	async setDirty(instanceIds) {
		this.runState.isDirty = true;
		if (grpDebugOn()) grpLog("2 · collection.setDirty", {
			count: instanceIds?.size ?? "all",
			instances: few(instanceIds),
			active: this.runState.active,
			autoReload: this.state.autoReload
		});
		if (!this.runState.active) return;
		let dirty = instanceIds;
		if (dirty && this.state.filterBySelection) {
			const col = this.col;
			const kept = /* @__PURE__ */ new Set();
			for (const id of dirty) if (col.isSelectedId(id)) kept.add(id);
			dirty = kept;
		}
		if (this.state.autoReload) if (dirty) {
			const filterUpdate = await this.filterManager.updateSelection(dirty);
			if (grpDebugOn()) grpLog("3 · filter.updateSelection", {
				updated: few(filterUpdate.updated),
				updatedCount: filterUpdate.updated.size,
				removed: few(filterUpdate.removed),
				removedCount: filterUpdate.removed.size
			});
			this.sortManager.updateSelection(filterUpdate.updated, filterUpdate.removed);
			if (this.groupManager.result.root) this.groupManager.updateSelection(filterUpdate.updated, filterUpdate.removed);
			else {
				grpLog("3b · no tree yet — full group()");
				await this.groupManager.group(this.sortManager.result.slots, true);
			}
			this.runState.isDirty = false;
		} else await this.update();
	}
	async update() {
		if (!this.col.isReady) return;
		const token = ++this.runToken;
		const status = this.filterManager.queryStatus;
		const searching = !!this.filterManager.state.query?.text;
		if (searching) status.running++;
		try {
			await afterPaint();
			if (token !== this.runToken) return;
			await this.recompute(token);
		} finally {
			if (searching) status.running--;
		}
	}
	async recompute(token) {
		const col = this.col;
		const count = col.slotCount();
		const deleted = col.deletedMask();
		const buf = new Int32Array(count);
		let n = 0;
		for (let s = 0; s < count; s++) if (!deleted[s]) buf[n++] = s;
		if (this.state.filterBySelection) {
			let k = 0;
			for (let i = 0; i < n; i++) if (col.isSelected(buf[i])) buf[k++] = buf[i];
			n = k;
		}
		const slots = n === count ? buf : buf.slice(0, n);
		const filterRes = await this.filterManager.filter(slots);
		if (token !== this.runToken) return;
		const sortRes = await this.sortManager.sort(filterRes.slots);
		if (token !== this.runToken) return;
		await this.groupManager.group(sortRes.slots, true);
		if (token !== this.runToken) return;
		this.runState.isDirty = false;
	}
	requestReload(kind) {
		this.runState.isDirty = true;
		if (!this.runState.active || !this.state.autoReload) return;
		this.pendingKind = maxReloadKind(this.pendingKind, kind);
		if (!this.reloadDone) this.reloadDone = new Promise((resolve) => {
			this.releaseReload = resolve;
		});
		if (this.reloadTimer) clearTimeout(this.reloadTimer);
		this.reloadTimer = setTimeout(async () => {
			const kind = this.pendingKind;
			this.pendingKind = null;
			this.reloadTimer = null;
			this.lastReloadError = null;
			try {
				if (kind) await this.runReload(kind);
			} catch (e) {
				this.lastReloadError = e;
				console.error("[collection] reload failed", e);
			}
			if (!this.reloadTimer) this.finishReload();
		}, RELOAD_DEBOUNCE_MS);
	}
	finishReload() {
		const release = this.releaseReload;
		this.reloadDone = null;
		this.releaseReload = null;
		release?.();
	}
	async runReload(kind) {
		if (kind === "filter") {
			await this.update();
			return;
		}
		const token = ++this.runToken;
		await afterPaint();
		if (token !== this.runToken) return;
		if (kind === "sort") {
			const sortRes = await this.sortManager.sort(this.filterManager.result.slots);
			if (token !== this.runToken) return;
			await this.groupManager.group(sortRes.slots, true);
			if (token !== this.runToken) return;
			this.runState.isDirty = false;
			return;
		}
		if (kind === "group") {
			await this.groupManager.group(this.sortManager.result.slots, true);
			if (token !== this.runToken) return;
			this.runState.isDirty = false;
			return;
		}
		if (kind === "sortGroups") {
			this.groupManager.sortGroups(true);
			this.runState.isDirty = false;
		}
	}
	async applyQuery(query) {
		this.filterManager.setQuery(query);
		await nextTick();
		if (!this.reloadDone) return this.disposed ? "cancelled" : "deferred";
		while (this.reloadDone) await this.reloadDone;
		if (this.disposed) return "cancelled";
		if (/* @__PURE__ */ toRaw(this.filterManager.state.query) !== /* @__PURE__ */ toRaw(query)) return "superseded";
		if (this.lastReloadError) throw this.lastReloadError;
		return "applied";
	}
	updateInstances(instanceIds) {
		this.pending = this.setDirty(instanceIds).catch((e) => {
			console.error("[collection] update failed", e);
		});
	}
	async settle() {
		for (;;) {
			if (this.reloadDone) {
				await this.reloadDone;
				continue;
			}
			if (!this.pending) return;
			const p = this.pending;
			await p;
			if (this.pending === p) this.pending = null;
		}
	}
	setActive(value) {
		this.runState.active = value;
		if (!value && this.reloadTimer) {
			clearTimeout(this.reloadTimer);
			this.reloadTimer = null;
			this.pendingKind = null;
			this.finishReload();
		}
	}
	dispose() {
		this.disposed = true;
		this.stops.forEach((stop) => stop());
		this.stops = [];
		this.readyStop?.();
		this.readyStop = null;
		this.changeEmitter().removeListener(this.boundUpdateInstances);
		if (this.reloadTimer) {
			clearTimeout(this.reloadTimer);
			this.reloadTimer = null;
		}
		this.pendingKind = null;
		this.finishReload();
		this.runState.active = false;
		this.runToken++;
	}
};
//#endregion
//#region test/sync/specs/sourceDelete.ts
function freshStores$1() {
	setActivePinia(createPinia());
	return {
		data: useDataStore(),
		column: useColumnStore()
	};
}
function setupProject$1() {
	resetMock();
	mock.state = {
		sequence: 10,
		fileSources: [{
			id: 1,
			dtype: "local",
			name: "animals",
			rootUrl: "/animals"
		}],
		folders: [{
			id: 1,
			sourceId: 1,
			parent: null,
			name: "animals",
			path: "/animals"
		}],
		propertyGroups: [],
		properties: [],
		tags: []
	};
	mock.rows = {
		content: {
			ids: [
				1,
				2,
				3,
				4
			],
			hashes: [
				"a",
				"b",
				"c",
				"d"
			]
		},
		file: {
			ids: [
				1,
				2,
				3,
				4
			],
			folderIds: [
				1,
				1,
				1,
				1
			],
			contentIds: [
				1,
				2,
				3,
				4
			],
			names: [
				"1.png",
				"2.png",
				"3.png",
				"4.png"
			],
			createdAt: [
				null,
				null,
				null,
				null
			]
		},
		instance: {
			ids: [],
			offsets: [0],
			contentIds: []
		},
		subcontent: {
			ids: [],
			parentIds: [],
			boxes: [],
			polygons: [],
			infos: []
		}
	};
	mock.deltas = [];
}
test("source deletion delta removes deleted contents from the collection without reload", async () => {
	setupProject$1();
	const { data } = freshStores$1();
	await data.init();
	await data.sync();
	const manager = new CollectionManager(/* @__PURE__ */ reactive(createCollectionState()));
	await manager.update();
	assert.deepEqual([...manager.result.root.slots].sort(), [
		0,
		1,
		2,
		3
	]);
	assert.equal(rowStore("content").slotCount(), 4);
	mock.deltas.push({
		reset: false,
		sequence: 20,
		fileSources: [],
		folders: [],
		rows: {},
		deleted: {
			content: [
				1,
				2,
				3,
				4
			],
			file: [
				1,
				2,
				3,
				4
			]
		},
		values: []
	});
	await data.sync();
	await manager.settle();
	assert.deepEqual([...manager.result.root.slots], [], "deleted contents must leave the collection");
});
test("FilterManager updateSelection treats deleted rows as removed", async () => {
	setupProject$1();
	const { data, column } = freshStores$1();
	await data.init();
	await data.sync();
	const contents = rowStore("content");
	const ids = contents.instanceIds();
	const filter = new FilterManager({
		get properties() {
			return data.properties;
		},
		get tags() {
			return data.tags;
		},
		get folders() {
			return data.folders;
		}
	}, createFilterState());
	filter.rowKind = "content";
	const slots = new Int32Array([
		0,
		1,
		2,
		3
	]);
	await filter.filter(slots);
	assert.deepEqual([...filter.result.slots], [
		0,
		1,
		2,
		3
	]);
	const removedId = ids[1];
	contents.removeRows([removedId]);
	const update = await filter.updateSelection(new Set([removedId]));
	assert.deepEqual([...filter.result.slots], [
		0,
		2,
		3
	]);
	assert.equal(update.removed.has(removedId), true);
	assert.equal(update.updated.has(removedId), false);
});
test("overlapping sync calls apply every delta in order", async () => {
	setupProject$1();
	const { data } = freshStores$1();
	await data.init();
	await data.sync();
	const manager = new CollectionManager(/* @__PURE__ */ reactive(createCollectionState()));
	await manager.update();
	assert.deepEqual([...manager.result.root.slots].sort(), [
		0,
		1,
		2,
		3
	]);
	mock.deltas.push({
		reset: false,
		sequence: 15,
		rows: {},
		deleted: {
			content: [1],
			file: [1]
		},
		values: []
	}, {
		reset: false,
		sequence: 20,
		rows: {},
		deleted: {
			content: [2],
			file: [2]
		},
		values: []
	});
	const first = data.sync();
	const second = data.sync();
	await Promise.all([first, second]);
	await manager.settle();
	assert.equal(data.lastSequence, 20);
	const ids = rowStore("content").instanceIds();
	assert.deepEqual([...manager.result.root.slots].map((s) => ids[s]).sort(), [3, 4]);
});
test("a large deletion asks for a real reload; a small one keeps the mask", async () => {
	const previous = globalThis.location;
	let reloaded = 0;
	globalThis.location = { reload: () => {
		reloaded++;
	} };
	try {
		setupProject$1();
		const { data } = freshStores$1();
		await data.init();
		await data.sync();
		mock.deltas.push({
			reset: false,
			sequence: 15,
			rows: {},
			deleted: {
				content: [1, 2],
				file: [1, 2]
			},
			values: []
		});
		await data.sync();
		assert.equal(data.reloadIfSparse(.4, 2), true, "half the rows dead: reload");
		assert.equal(data.reloadIfSparse(.4, 2), false, "a reload already on its way is not asked twice");
		assert.equal(reloaded, 1);
	} finally {
		if (previous === void 0) delete globalThis.location;
		else globalThis.location = previous;
	}
	let smallReloaded = 0;
	globalThis.location = { reload: () => {
		smallReloaded++;
	} };
	try {
		setupProject$1();
		const { data } = freshStores$1();
		await data.init();
		await data.sync();
		mock.deltas.push({
			reset: false,
			sequence: 15,
			rows: {},
			deleted: {
				content: [1],
				file: [1]
			},
			values: []
		});
		await data.sync();
		assert.equal(data.reloadIfSparse(.4, 2), false, "one removed row stays on the mask");
		assert.equal(smallReloaded, 0);
	} finally {
		delete globalThis.location;
	}
});
//#endregion
//#region test/sync/stubs/vueI18n.ts
function useI18n() {
	return { locale: { value: "en" } };
}
//#endregion
//#region test/sync/stubs/mediaStore.ts
function useMediaStore() {
	return {
		init: async () => {},
		clear() {}
	};
}
//#endregion
//#region test/sync/stubs/uiStore.ts
function useUiStore() {
	return {
		init: async () => {},
		reset() {}
	};
}
//#endregion
//#region src/data/stores/projectStore.ts
/** The open project: opening it, its jobs, its plugins and the preferences of the user in it. */
var useProjectStore = defineStore("projectStore", () => {
	const dataStore = useDataStore();
	const tabStore = useTabStore();
	const actionStore = useActionStore();
	const { locale } = useI18n();
	const loaded = /* @__PURE__ */ ref(false);
	const showTutorial = /* @__PURE__ */ ref(false);
	const jobs = /* @__PURE__ */ ref([]);
	const plugins = /* @__PURE__ */ ref([]);
	const uiState = /* @__PURE__ */ ref();
	async function init() {
		if (loaded.value) return;
		if (!usePanopticStore().isProjectLoaded) return;
		const progress = useProjectLoadStore();
		progress.planFront("state", "ui_state", "data", "vectors", "interface", "tabs", "tree", "history", "actions");
		try {
			await progress.track("state", async () => {
				[jobs.value, plugins.value] = await Promise.all([apiGetJobs(), apiGetPluginsInfo()]);
			});
			await progress.track("ui_state", () => loadUiState());
			if (localStorage.getItem("tutorialFinished") != "true") showTutorial.value = true;
			loaded.value = true;
			await Promise.all([
				dataStore.init(),
				progress.track("vectors", () => useMediaStore().init()),
				progress.track("interface", () => useUiStore().init())
			]);
			await progress.track("actions", () => actionStore.init());
		} catch (e) {
			console.error("[projectStore] the project did not open", e);
			progress.fail(e?.response?.data?.message || e?.message || String(e));
			return;
		}
		progress.reset();
	}
	function clear() {
		loaded.value = false;
		jobs.value = [];
		plugins.value = [];
		uiState.value = void 0;
		dataStore.clear();
		useMediaStore().clear();
		tabStore.clear();
		actionStore.clear();
		useUiStore().reset();
	}
	/** Run an action to its end. Undefined when it failed or was stopped: the user is told why. */
	async function call(req) {
		const panoptic = usePanopticStore();
		try {
			const { job, result } = await apiRunAction(req);
			if (job.notifs?.length) panoptic.notify(job.notifs);
			if (result.kind === "done" && result.message) panoptic.notify({
				type: NotifType.INFO,
				name: result.name ?? req.function,
				message: result.message
			});
			await dataStore.sync();
			return result;
		} catch (e) {
			if (!(e instanceof JobError)) return void 0;
			if (e.job.notifs?.length) panoptic.notify(e.job.notifs);
			else if (!e.cancelled) panoptic.notify({
				type: NotifType.ERROR,
				name: req.function,
				message: e.message
			});
			return;
		}
	}
	let activeJobIds = /* @__PURE__ */ new Set();
	let catchingUp = null;
	let catchUpAgain = false;
	/** Catch up on data after jobs ended, once for all of them that ended together. */
	function catchUp() {
		if (!dataStore.isLoaded) return;
		if (catchingUp) {
			catchUpAgain = true;
			return;
		}
		catchingUp = (async () => {
			do {
				catchUpAgain = false;
				await dataStore.sync();
				if (!activeJobIds.size && dataStore.isLoaded) dataStore.reloadIfSparse();
			} while (catchUpAgain);
		})().catch(() => {}).finally(() => {
			catchingUp = null;
			if (catchUpAgain) catchUp();
		});
	}
	/** Every listed job of the project, pushed by the backend. */
	function importJobs(list) {
		const active = new Set(list.filter((j) => j.status === "queued" || j.status === "running" || j.status === "stopping").map((j) => j.id));
		const ended = [...activeJobIds].filter((id) => !active.has(id));
		activeJobIds = active;
		if (ended.length) catchUp();
		jobs.value = list;
	}
	function getJob(id) {
		return jobs.value.find((j) => j.id === id) ?? null;
	}
	async function stopJob(id) {
		await apiStopJob(id);
	}
	async function dismissJob(id) {
		await apiDismissJob(id);
	}
	async function dismissFinishedJobs() {
		await apiDismissFinishedJobs();
	}
	async function setPluginParams(plugin, params) {
		plugins.value = await apiSetPluginParams(plugin, params);
	}
	/** The plugins changed: they and their actions are read again. */
	async function fetchPluginsInfo() {
		if (!loaded.value) return;
		plugins.value = await apiGetPluginsInfo();
		await actionStore.reload();
	}
	async function stopPlugin(name) {
		plugins.value = await apiStopPlugin(name);
	}
	async function startPlugin(name) {
		plugins.value = await apiStartPlugin(name);
	}
	async function loadUiState() {
		const saved = (await apiGetUIData())[UIDataKeys.STATE] ?? {};
		if (saved.lang) locale.value = saved.lang;
		uiState.value = {
			...saved,
			similarityIntervals: saved.similarityIntervals ?? {},
			similarityImageSize: saved.similarityImageSize || 70
		};
	}
	async function setLang(lang) {
		uiState.value.lang = lang;
		await saveUiState();
	}
	async function saveUiState() {
		await apiSetUIData({ [UIDataKeys.STATE]: uiState.value });
	}
	async function updateScoreInterval(funcId, interval) {
		uiState.value.similarityIntervals[funcId] = deepCopy(interval);
		await saveUiState();
	}
	return {
		loaded,
		jobs,
		plugins,
		uiState,
		showTutorial,
		init,
		clear,
		call,
		importJobs,
		getJob,
		stopJob,
		dismissJob,
		dismissFinishedJobs,
		setPluginParams,
		fetchPluginsInfo,
		stopPlugin,
		startPlugin,
		saveUiState,
		setLang,
		updateScoreInterval
	};
});
//#endregion
//#region test/sync/specs/jobCatchUp.ts
function freshStores() {
	setActivePinia(createPinia());
	return {
		data: useDataStore(),
		project: useProjectStore()
	};
}
function setupProject() {
	resetMock();
	mock.state = {
		sequence: 10,
		fileSources: [{
			id: 1,
			dtype: "local",
			name: "animals",
			rootUrl: "/animals"
		}],
		folders: [{
			id: 1,
			sourceId: 1,
			parent: null,
			name: "animals",
			path: "/animals"
		}],
		propertyGroups: [],
		properties: [],
		tags: []
	};
	mock.rows = {
		content: {
			ids: [
				1,
				2,
				3,
				4
			],
			hashes: [
				"a",
				"b",
				"c",
				"d"
			]
		},
		file: {
			ids: [
				1,
				2,
				3,
				4
			],
			folderIds: [
				1,
				1,
				1,
				1
			],
			contentIds: [
				1,
				2,
				3,
				4
			],
			names: [
				"1.png",
				"2.png",
				"3.png",
				"4.png"
			],
			createdAt: [
				null,
				null,
				null,
				null
			]
		},
		instance: {
			ids: [],
			offsets: [0],
			contentIds: []
		},
		subcontent: {
			ids: [],
			parentIds: [],
			boxes: [],
			polygons: [],
			infos: []
		}
	};
	mock.deltas = [];
}
var job = (id, status, action) => ({
	id,
	status,
	action
});
var flush = () => new Promise((r) => setTimeout(r, 20));
test("a deletion still running does not reload when another job ends or it progresses", async () => {
	setupProject();
	const { data, project } = freshStores();
	await data.init();
	await data.sync();
	let reloads = 0;
	data.reloadIfSparse = () => {
		reloads++;
		return false;
	};
	const deleting = job("DeleteSourceTask#1", "queued", "source.delete");
	const counting = job("count.folders#1", "running", "count.folders");
	project.importJobs([deleting]);
	project.importJobs([{
		...deleting,
		status: "running"
	}]);
	project.importJobs([{
		...deleting,
		status: "running",
		done: 4,
		total: 8
	}]);
	project.importJobs([{
		...deleting,
		status: "running"
	}, counting]);
	project.importJobs([{
		...deleting,
		status: "running"
	}]);
	await flush();
	assert.equal(reloads, 0, "a running deletion must not reload the page");
	project.importJobs([{
		...deleting,
		status: "done"
	}]);
	await flush();
	assert.equal(reloads, 1, "the settled deletion asks for the sparse reload");
});
test("jobs that end together coalesce their data catch-up and reload", async () => {
	setupProject();
	const { data, project } = freshStores();
	await data.init();
	await data.sync();
	let syncs = 0, reloads = 0;
	const sync = data.sync.bind(data);
	data.sync = () => {
		syncs++;
		return sync();
	};
	data.reloadIfSparse = () => {
		reloads++;
		return true;
	};
	const deleting = job("DeleteSourceTask#1", "running", "source.delete");
	const counting = job("count.rows#1", "running", "count.rows");
	project.importJobs([deleting, counting]);
	await flush();
	assert.equal(syncs, 0);
	project.importJobs([{
		...deleting,
		status: "done"
	}, {
		...counting,
		status: "done"
	}]);
	await flush();
	assert.equal(syncs, 1, "one catch-up for the jobs that ended together");
	assert.equal(reloads, 1);
});
//#endregion
